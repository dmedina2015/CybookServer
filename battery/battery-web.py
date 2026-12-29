#!/usr/bin/env python3
import base64
import calendar
import fcntl
import glob
import hmac
import http.server
import json
import os
import pty
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import termios
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, "/root")
import battery as batt

PORT = 8082
HOSTNAME = socket.gethostname()
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
CLK_TCK = os.sysconf("SC_CLK_TCK")
FILE_DENY = ("/proc", "/sys", "/dev")
CRITICAL_PREFIXES = ("/bin", "/boot", "/etc", "/lib", "/lib64", "/opt", "/sbin", "/usr", "/var")
PORTAL_USER = "admin"
PORTAL_PASSWORD_FILE = "/root/portal-password.txt"


def _load_portal_password():
    env_pw = os.environ.get("CYBOOK_PORTAL_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    try:
        with open(PORTAL_PASSWORD_FILE, "r", errors="replace") as f:
            pw = f.read().strip()
            if pw:
                return pw
    except FileNotFoundError:
        pass
    pw = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
    try:
        fd = os.open(PORTAL_PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(pw + "\n")
    except Exception:
        pass
    return pw


PORTAL_PASSWORD = _load_portal_password()


def _norm_portal_path(p):
    if not p or "\x00" in str(p):
        raise ValueError("invalid path")
    return os.path.normpath(os.path.join("/", str(p)))


def _is_deletable_path(p):
    try:
        n = _norm_portal_path(p)
    except Exception:
        return False
    if n == "/" or os.path.dirname(n) == "/":
        return False
    for d in FILE_DENY + CRITICAL_PREFIXES:
        if n == d or n.startswith(d + "/"):
            return False
    return True


def _delete_path(raw, typed=None):
    n = _norm_portal_path(raw)
    if not _is_deletable_path(n):
        raise PermissionError("protected path")
    parent_real = os.path.realpath(os.path.dirname(n))
    resolved = os.path.normpath(os.path.join(parent_real, os.path.basename(n)))
    if not _is_deletable_path(resolved):
        raise PermissionError("protected path")
    st = os.lstat(n)
    is_link = stat.S_ISLNK(st.st_mode)
    is_dir = stat.S_ISDIR(st.st_mode) and not is_link
    if is_dir and str(typed or "").strip() != os.path.basename(n):
        raise ValueError("type the folder name to confirm")
    if is_dir:
        shutil.rmtree(n)
    else:
        os.remove(n)

_lock = threading.Lock()
_state = {
    "prev_cpu": None,
    "last_cpu_pct": 0.0,
    "prev_procs": {},
}
_iw_cache = {"t": 0.0, "data": {}}
_sessions = {}
_sessions_lock = threading.Lock()
_power_lock = threading.Lock()
_power_state = {"busy": False}
_speed_lock = threading.Lock()
_speed_state = {"running": False, "result": None}
_svc_lock = threading.Lock()
_svc_busy = set()
_status_cache_lock = threading.Lock()
_status_cache = {"t": 0.0, "data": None}
SERVICE_ACTIONS = {
    "adguard": ("start", "stop", "restart"),
    "portal": ("restart",),
    "doom": ("start", "stop", "restart"),
    "vnc": ("start", "stop", "restart"),
    "webdav": ("start", "stop", "restart"),
    "ssh": ("start", "stop", "restart"),
    "tailscale": ("start", "stop", "restart"),
}


def _read(path):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def _meminfo():
    d = {}
    for line in _read("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        parts = v.split()
        if not parts:
            continue
        try:
            d[k] = int(parts[0])
        except ValueError:
            pass
    return d


def _cpu_sample():
    lines = _read("/proc/stat").splitlines()
    if not lines:
        return None
    f = lines[0].split()
    if not f or f[0] != "cpu":
        return None
    vals = [int(x) for x in f[1:9]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def _cpu_percent():
    snap = _cpu_sample()
    if not snap:
        return 0.0, 0
    total, idle = snap
    with _lock:
        pct = _state["last_cpu_pct"]
        delta_total = 0
        prev = _state["prev_cpu"]
        if prev is not None:
            dt = total - prev[0]
            di = idle - prev[1]
            if dt > 0:
                pct = max(0.0, min(100.0, 100.0 * (dt - di) / dt))
                _state["last_cpu_pct"] = pct
                delta_total = dt
        _state["prev_cpu"] = (total, idle)
    return pct, delta_total


def _cpu_info():
    txt = _read("/proc/cpuinfo")
    hardware = None
    for l in txt.splitlines():
        if l.lower().startswith("hardware"):
            hardware = l.split(":", 1)[1].strip()
    m = re.search(r"ARMv\d+ Processor rev \d+ \(v\d+l\)", txt)
    label = m.group(0) if m else (hardware or "ARMv7")
    freq = None
    for p in ("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq",
              "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_cur_freq"):
        try:
            khz = int(_read(p).strip())
            if khz > 0:
                freq = round(khz / 1000.0)
                break
        except Exception:
            pass
    return {"model": label, "freq_mhz": freq, "cores": 1}


def _temp_c():
    for p in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            v = int(_read(p).strip())
            if v > 1000:
                v = v / 1000.0
            if -40 < v < 150:
                return round(v, 1)
        except Exception:
            pass
    for p in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_input")):
        try:
            v = int(_read(p).strip())
            if v > 1000:
                v = v / 1000.0
            if -40 < v < 150:
                return round(v, 1)
        except Exception:
            pass
    return None


def _host_ip():
    for ifname in ("wlan0", "eth0"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                ifr = struct.pack("16sH14s", ifname.encode(), socket.AF_INET, b"\0" * 14)
                res = fcntl.ioctl(s.fileno(), 0x8915, ifr)
                return socket.inet_ntoa(res[20:24])
            finally:
                s.close()
        except Exception:
            continue
    return None


def _iw_link():
    now = time.time()
    if now - _iw_cache["t"] < 10 and _iw_cache["data"]:
        return _iw_cache["data"]
    info = {}
    iw = shutil.which("iw") or "/usr/sbin/iw"
    if os.path.exists(iw):
        try:
            out = subprocess.check_output([iw, "dev", "wlan0", "link"],
                                          stderr=subprocess.DEVNULL, timeout=2).decode(errors="replace")
            for l in out.splitlines():
                ls = l.strip()
                if ls.startswith("SSID:"):
                    info["ssid"] = ls.split(":", 1)[1].strip()
                elif ls.startswith("freq:"):
                    info["freq_mhz"] = ls.split(":", 1)[1].strip().split()[0]
                elif ls.startswith("signal:"):
                    mm = re.search(r"(-?\d+)\s*dBm", ls)
                    if mm:
                        info["signal_dbm"] = int(mm.group(1))
                elif ls.startswith("rx bitrate:"):
                    info["rx_bitrate"] = ls.split(":", 1)[1].strip()
                elif ls.startswith("tx bitrate:"):
                    info["tx_bitrate"] = ls.split(":", 1)[1].strip()
        except Exception:
            pass
    for l in _read("/proc/net/wireless").splitlines()[2:]:
        if l.strip().startswith("wlan0:"):
            parts = l.split(":", 1)[1].split()
            try:
                q = float(parts[1].rstrip("."))
                lev = float(parts[2].rstrip("."))
                if q:
                    info["quality"] = q
                if lev and lev < 0:
                    info["signal_dbm"] = int(lev)
                    info["quality"] = min(100.0, max(0.0, 2.0 * (lev + 100.0)))
            except Exception:
                pass
    _iw_cache["t"] = now
    _iw_cache["data"] = info
    return info


def _network():
    ip = _host_ip()
    w = _iw_link()
    return {"iface": "wlan0", "ip": ip, "ssid": w.get("ssid"),
            "signal_dbm": w.get("signal_dbm"), "quality": w.get("quality"),
            "freq_mhz": w.get("freq_mhz"),
            "rx_bitrate": w.get("rx_bitrate"), "tx_bitrate": w.get("tx_bitrate")}


def _speed_view():
    with _speed_lock:
        return {"running": _speed_state["running"], "result": _speed_state["result"]}


def _speedtest_run():
    with _speed_lock:
        if _speed_state["running"]:
            raise RuntimeError("speed test already in progress")
        _speed_state["running"] = True
    result = {"ok": False, "time": time.time(), "server": "speed.cloudflare.com"}
    warnings = []
    ua = "Mozilla/5.0 (X11; Linux armv7l) CybookPortal/1.0"
    try:
        lats = []
        for _ in range(3):
            t0 = time.monotonic()
            try:
                s = socket.create_connection(("1.1.1.1", 443), timeout=3.0)
                s.close()
                lats.append((time.monotonic() - t0) * 1000.0)
            except Exception:
                pass
        if lats:
            result["latency_ms"] = round(sum(lats) / len(lats), 1)
        try:
            req = urllib.request.Request("https://speed.cloudflare.com/__down?bytes=10000000",
                                         headers={"User-Agent": ua, "Accept": "*/*"})
            t0 = time.monotonic()
            r = urllib.request.urlopen(req, timeout=8)
            total = 0
            while True:
                if time.monotonic() - t0 >= 6.0:
                    break
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
            dt = time.monotonic() - t0
            try:
                r.close()
            except Exception:
                pass
            if total > 0 and dt > 0:
                result["down_bytes"] = total
                result["down_mbps"] = round(total * 8 / dt / 1e6, 2)
                result["down_mbs"] = round(total / dt / 1e6, 2)
            else:
                warnings.append("empty download")
        except Exception as e:
            warnings.append("download: %s" % type(e).__name__)
        try:
            data = b"\x00" * 1000000
            req = urllib.request.Request("https://speed.cloudflare.com/__up", data=data,
                                         headers={"User-Agent": ua,
                                                  "Content-Type": "application/octet-stream"},
                                         method="POST")
            t0 = time.monotonic()
            r = urllib.request.urlopen(req, timeout=10)
            try:
                r.read(256)
            except Exception:
                pass
            dt = time.monotonic() - t0
            if dt > 0:
                result["up_bytes"] = len(data)
                result["up_mbps"] = round(len(data) * 8 / dt / 1e6, 2)
                result["up_mbs"] = round(len(data) / dt / 1e6, 2)
        except Exception as e:
            warnings.append("upload: %s" % type(e).__name__)
        if result.get("down_mbps") is not None or result.get("up_mbps") is not None:
            result["ok"] = True
        if warnings:
            result["warnings"] = warnings
    except Exception as e:
        result["error"] = str(e)
    result["time"] = time.time()
    with _speed_lock:
        _speed_state["running"] = False
        _speed_state["result"] = result
    return result


def _parse_ports():
    tcp, udp = set(), set()
    for path, dest, only_listen in (("/proc/net/tcp", tcp, True),
                                    ("/proc/net/tcp6", tcp, True),
                                    ("/proc/net/udp", udp, False),
                                    ("/proc/net/udp6", udp, False)):
        for l in _read(path).splitlines()[1:]:
            p = l.split()
            if len(p) < 4:
                continue
            try:
                port = int(p[1].rsplit(":", 1)[1], 16)
                state = p[3]
            except Exception:
                continue
            if only_listen and state != "0A":
                continue
            dest.add(port)
    return tcp, udp


def _proc_cmd(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return f.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _pid_running(pid):
    try:
        with open("/proc/%d/stat" % pid, "r", errors="replace") as f:
            s = f.read()
        rp = s.rfind(")")
        if rp < 0:
            return False
        return s[rp + 2:].split()[0] != "Z"
    except Exception:
        return False


def _find_pids(match):
    out = []
    me = os.getpid()
    try:
        names = os.listdir("/proc")
    except Exception:
        return out
    for x in names:
        if not x.isdigit():
            continue
        pid = int(x)
        if pid == me:
            continue
        cmd = _proc_cmd(pid)
        if cmd and _pid_running(pid) and match(cmd):
            out.append(pid)
    return out


def _basename0(cmd):
    parts = cmd.split()
    return parts[0].rsplit("/", 1)[-1] if parts else ""


def _wait_pids_gone(pids, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if not any(_pid_running(p) for p in pids):
            return True
        time.sleep(0.1)
    return not any(_pid_running(p) for p in pids)


def _terminate_pids(pids, timeout=6.0, kill_after=False):
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except Exception:
            pass
    if _wait_pids_gone(pids, timeout):
        return True
    if kill_after:
        for p in pids:
            try:
                os.kill(p, signal.SIGKILL)
            except Exception:
                pass
        return _wait_pids_gone(pids, 1.5)
    return False


def _adguard_pids():
    pids = set(_find_pids(lambda c: "AdGuardHome" in c))
    try:
        p = int(_read("/tmp/adguard.pid").strip())
        if p > 1 and _pid_running(p) and "AdGuardHome" in _proc_cmd(p):
            pids.add(p)
    except Exception:
        pass
    return sorted(pids)


def _tailscale_pids():
    return _find_pids(lambda c: _basename0(c) == "tailscaled")


def _lighttpd_pids():
    return _find_pids(lambda c: _basename0(c) == "lighttpd")


def _dropbear_pids():
    return _find_pids(lambda c: _basename0(c) == "dropbear")


def _doom_pids():
    return _find_pids(lambda c: "doomgeneric-web" in c or "doom-web.py" in c)


def _vnc_pids():
    return _find_pids(lambda c: _basename0(c) in ("Xvfb", "x11vnc", "icewm"))


def _tailscale_online():
    return bool(_tailscale_pids()) and os.path.exists("/var/run/tailscale/tailscaled.sock")


def _svc_spawn(argv, logpath, cwd=None, env=None):
    logf = open(logpath, "ab")
    try:
        return subprocess.Popen(argv, cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=logf,
                                stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)
    finally:
        logf.close()


def _svc_start_adguard():
    if _adguard_pids():
        return "AdGuard Home is already running"
    if time.gmtime().tm_year < 2025:
        raise RuntimeError("invalid clock; wait for SNTP before starting AdGuard")
    if not os.path.isfile("/opt/AdGuardHome/AdGuardHome"):
        raise RuntimeError("AdGuard Home binary not found")
    try:
        os.remove("/tmp/adguard.pid")
    except Exception:
        pass
    _svc_spawn(["/opt/AdGuardHome/AdGuardHome", "-w", "/opt/AdGuardHome",
                "-c", "/opt/AdGuardHome/AdGuardHome.yaml", "--no-check-update",
                "--pidfile", "/tmp/adguard.pid"], "/tmp/adguard.log", cwd="/opt/AdGuardHome")
    time.sleep(0.5)
    if not _adguard_pids():
        raise RuntimeError("AdGuard Home did not start (see /tmp/adguard.log)")
    return "AdGuard Home started (DNS/UI come up in ~30s)"


def _svc_stop_adguard():
    pids = _adguard_pids()
    if not pids:
        return "AdGuard Home was already stopped"
    if not _terminate_pids(pids, 8.0):
        raise RuntimeError("AdGuard Home did not stop within 8s")
    try:
        p = int(_read("/tmp/adguard.pid").strip())
        if p in pids:
            os.remove("/tmp/adguard.pid")
    except Exception:
        pass
    return "AdGuard Home stopped"


def _svc_start_tailscale():
    if _tailscale_pids():
        return "Tailscale is already running"
    for d in ("/var/lib/tailscale", "/var/run/tailscale"):
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
    sock = "/var/run/tailscale/tailscaled.sock"
    if os.path.exists(sock):
        try:
            os.remove(sock)
        except Exception:
            pass
    env = os.environ.copy()
    env["GOMEMLIMIT"] = "48MiB"
    env["GOGC"] = "50"
    _svc_spawn(["/usr/sbin/tailscaled", "--tun=userspace-networking",
                "--state=/var/lib/tailscale/tailscaled.state",
                "--socket=/var/run/tailscale/tailscaled.sock",
                "--port=41641", "--no-logs-no-support"], "/root/tailscale.log", env=env)
    time.sleep(0.6)
    if not _tailscale_pids():
        raise RuntimeError("tailscaled did not start (see /root/tailscale.log)")
    return "Tailscale started"


def _svc_stop_tailscale():
    pids = _tailscale_pids()
    if not pids:
        return "Tailscale was already stopped"
    if not _terminate_pids(pids, 6.0, kill_after=True):
        raise RuntimeError("tailscaled did not stop")
    try:
        os.remove("/var/run/tailscale/tailscaled.sock")
    except Exception:
        pass
    return "Tailscale stopped"


def _svc_start_webdav():
    if _lighttpd_pids():
        return "WebDAV is already running"
    if not os.path.isfile("/usr/sbin/lighttpd") or not os.path.isfile("/etc/lighttpd/webdav.conf"):
        raise RuntimeError("lighttpd or /etc/lighttpd/webdav.conf not found")
    try:
        os.remove("/tmp/lighttpd.pid")
    except Exception:
        pass
    _svc_spawn(["/usr/sbin/lighttpd", "-f", "/etc/lighttpd/webdav.conf"], "/tmp/lighttpd-start.log")
    time.sleep(0.7)
    if not _lighttpd_pids():
        raise RuntimeError("WebDAV did not start (see /tmp/lighttpd-error.log)")
    return "WebDAV started"


def _svc_stop_webdav():
    pids = _lighttpd_pids()
    if not pids:
        return "WebDAV was already stopped"
    if not _terminate_pids(pids, 5.0, kill_after=True):
        raise RuntimeError("WebDAV did not stop")
    try:
        os.remove("/tmp/lighttpd.pid")
    except Exception:
        pass
    return "WebDAV stopped"


def _svc_start_ssh():
    if _dropbear_pids():
        return "SSH/SFTP is already running"
    binp = shutil.which("dropbear") or "/usr/sbin/dropbear"
    if not os.path.isfile(binp):
        raise RuntimeError("dropbear not found")
    _svc_spawn([binp, "-F", "-E", "-p", "22"], "/tmp/dropbear.log")
    time.sleep(0.5)
    if not _dropbear_pids():
        raise RuntimeError("dropbear did not start (see /tmp/dropbear.log)")
    return "SSH/SFTP started"


def _svc_stop_ssh():
    pids = _dropbear_pids()
    if not pids:
        return "SSH/SFTP was already stopped"
    if not _terminate_pids(pids, 3.0, kill_after=True):
        raise RuntimeError("dropbear did not stop")
    return "SSH/SFTP stopped (sessions closed)"


def _svc_start_doom():
    if _doom_pids():
        return "Doom Web is already running"
    if not os.path.isfile("/root/play-doom-web.sh"):
        raise RuntimeError("play-doom-web.sh script not found")
    _svc_spawn(["/root/play-doom-web.sh"], "/tmp/doom-start.log", cwd="/root")
    return "Doom Web starting (port 8080 in ~2s)"


def _svc_stop_doom():
    if os.path.isfile("/root/stop-doom-web.sh"):
        try:
            subprocess.run(["/root/stop-doom-web.sh"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
        except Exception:
            pass
    pids = _doom_pids()
    if pids:
        _terminate_pids(pids, 2.0, kill_after=True)
    return "Doom Web stopped"


def _svc_start_vnc():
    if _vnc_pids():
        return "VNC desktop is already running"
    if not os.path.isfile("/root/start-gui.sh"):
        raise RuntimeError("start-gui.sh script not found")
    _svc_spawn(["/root/start-gui.sh"], "/tmp/start-gui.log", cwd="/root")
    return "VNC desktop starting (port 5900 in a few seconds)"


def _svc_stop_vnc():
    if os.path.isfile("/root/stop-gui.sh"):
        try:
            subprocess.run(["/root/stop-gui.sh"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
    pids = _vnc_pids()
    if pids:
        _terminate_pids(pids, 2.0, kill_after=True)
    return "VNC desktop stopped"


def _svc_action(service, action):
    if service not in SERVICE_ACTIONS or action not in SERVICE_ACTIONS[service]:
        raise ValueError("invalid service or action")
    with _svc_lock:
        if service in _svc_busy:
            raise RuntimeError("an action is already in progress for this service")
        _svc_busy.add(service)
    try:
        if service == "adguard":
            if action == "start":
                msg = _svc_start_adguard()
            elif action == "stop":
                msg = _svc_stop_adguard()
            else:
                _svc_stop_adguard()
                msg = _svc_start_adguard().replace("started", "restarted")
        elif service == "portal":
            pid = os.getpid()
            helper = ("sleep 1.0; kill -TERM %d 2>/dev/null; sleep 0.3; kill -KILL %d 2>/dev/null; "
                      "sleep 0.4; exec python3 /root/battery-web.py >> /tmp/battery-web.log 2>&1") % (pid, pid)
            subprocess.Popen(["/bin/busybox", "sh", "-c", helper],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
            msg = "Portal restarting (~2s)"
        elif service == "tailscale":
            if action == "start":
                msg = _svc_start_tailscale()
            elif action == "stop":
                msg = _svc_stop_tailscale()
            else:
                _svc_stop_tailscale()
                msg = _svc_start_tailscale().replace("started", "restarted")
        elif service == "webdav":
            if action == "start":
                msg = _svc_start_webdav()
            elif action == "stop":
                msg = _svc_stop_webdav()
            else:
                _svc_stop_webdav()
                msg = _svc_start_webdav().replace("started", "restarted")
        elif service == "ssh":
            if action == "start":
                msg = _svc_start_ssh()
            elif action == "stop":
                msg = _svc_stop_ssh()
            else:
                _svc_stop_ssh()
                msg = _svc_start_ssh().replace("started", "restarted")
        elif service == "doom":
            if action == "start":
                msg = _svc_start_doom()
            elif action == "stop":
                msg = _svc_stop_doom()
            else:
                _svc_stop_doom()
                msg = _svc_start_doom().replace("starting", "restarting")
        elif service == "vnc":
            if action == "start":
                msg = _svc_start_vnc()
            elif action == "stop":
                msg = _svc_stop_vnc()
            else:
                _svc_stop_vnc()
                msg = _svc_start_vnc().replace("starting", "restarting")
        else:
            raise ValueError("invalid service")
        try:
            with open("/root/service-action.log", "a") as f:
                f.write("%s service=%s action=%s ok: %s\n" %
                        (time.strftime("%Y-%m-%d %H:%M:%S"), service, action, msg))
        except Exception:
            pass
        return msg
    except Exception as e:
        try:
            with open("/root/service-action.log", "a") as f:
                f.write("%s service=%s action=%s ERROR: %s\n" %
                        (time.strftime("%Y-%m-%d %H:%M:%S"), service, action, e))
        except Exception:
            pass
        raise
    finally:
        with _svc_lock:
            _svc_busy.discard(service)


def _services(tcp, udp):
    def ot(port):
        return port in tcp
    def ou(port):
        return port in udp or port in tcp
    ag_ui = ot(3000)
    ag_dns = ou(53)
    return [
        {"id": "adguard", "name": "AdGuard Home", "port": 3000, "proto": "http", "kind": "http",
         "online": ag_ui and ag_dns, "partial": ag_ui != ag_dns,
         "desc": "DNS/DHCP :53 + filters/dashboard :3000", "hint": "",
         "control": "adguard", "actions": ["start", "stop", "restart"]},
        {"id": "portal", "name": "Health Dashboard", "port": 8082, "proto": "http", "kind": "http",
         "online": ot(8082), "desc": "This page (server monitor)", "hint": "",
         "control": "portal", "actions": ["restart"]},
        {"id": "doom", "name": "Doom Web", "port": 8080, "proto": "http", "kind": "http",
         "online": ot(8080), "desc": "Browser game (Freedoom)", "hint": "",
         "control": "doom", "actions": ["start", "stop", "restart"]},
        {"id": "vnc", "name": "VNC Desktop", "port": 5900, "proto": "vnc", "kind": "vnc",
         "online": ot(5900), "desc": "XFCE desktop over VNC (on demand)", "hint": "",
         "control": "vnc", "actions": ["start", "stop", "restart"]},
        {"id": "webdav", "name": "WebDAV (files)", "port": 8083, "proto": "http", "kind": "http",
         "online": ot(8083), "desc": "Shared folder /srv/share (user share, digest auth)", "hint": "",
         "control": "webdav", "actions": ["start", "stop", "restart"]},
        {"id": "ssh", "name": "SSH + SFTP (dropbear)", "port": 22, "proto": "ssh", "kind": "ssh",
         "online": ot(22), "desc": "Root access via SSH key (SFTP included)", "hint": "root@" + HOSTNAME,
         "control": "ssh", "actions": ["start", "stop", "restart"]},
        {"id": "tailscale", "name": "Tailscale VPN", "port": None, "proto": "vpn", "kind": "none",
         "online": _tailscale_online(), "desc": "Tailnet VPN + remote access (userspace, no exit node)", "hint": "",
         "control": "tailscale", "actions": ["start", "stop", "restart"]},
    ]


def _fmt_cputime(ticks):
    secs = ticks / float(CLK_TCK)
    h = int(secs // 3600)
    m = int((secs % 3600) // 60)
    s = secs % 60
    if h:
        return "%d:%02d:%02d" % (h, m, int(s))
    return "%d:%04.1f" % (m, s)


def _processes(delta_total, total_kb):
    snap = {}
    try:
        pids = [int(x) for x in os.listdir("/proc") if x.isdigit()]
    except Exception:
        pids = []
    for pid in pids:
        try:
            st = _read("/proc/%d/stat" % pid)
            rp = st.rfind(")")
            if rp < 0:
                continue
            rest = st[rp + 2:].split()
            if len(rest) < 22:
                continue
            state = rest[0]
            utime = int(rest[11]); stime = int(rest[12])
            nice = int(rest[16]); threads = int(rest[17])
            vsize = int(rest[20]); rss = int(rest[21])
            cmdline = _read("/proc/%d/cmdline" % pid).replace("\0", " ").strip()
            if not cmdline:
                continue
            try:
                uid = os.stat("/proc/%d" % pid).st_uid
            except Exception:
                uid = None
            snap[pid] = {"ticks": utime + stime, "rss": rss, "vsize": vsize,
                         "state": state, "nice": nice, "threads": threads,
                         "cmd": cmdline, "uid": uid}
        except Exception:
            continue
    with _lock:
        prev = _state["prev_procs"]
        _state["prev_procs"] = {pid: s["ticks"] for pid, s in snap.items()}
    out = []
    for pid, s in snap.items():
        cpu = 0.0
        if delta_total > 0:
            pt = prev.get(pid)
            if pt is not None:
                d = s["ticks"] - pt
                if d > 0:
                    cpu = min(100.0, 100.0 * d / delta_total)
        rss_bytes = s["rss"] * PAGE_SIZE
        out.append({
            "pid": pid,
            "cpu": round(cpu, 1),
            "rss_mb": round(rss_bytes / 1048576.0, 1),
            "virt_mb": round(s["vsize"] / 1048576.0, 1),
            "mem_pct": round(rss_bytes / 1024.0 / total_kb * 100.0, 1) if total_kb else 0.0,
            "state": s["state"],
            "nice": s["nice"],
            "threads": s["threads"],
            "time_ticks": s["ticks"],
            "time": _fmt_cputime(s["ticks"]),
            "cmd": s["cmd"],
            "user": "root" if s["uid"] == 0 else (str(s["uid"]) if s["uid"] is not None else "?"),
            "protected": pid == 1 or pid == os.getpid(),
        })
    out.sort(key=lambda p: (-p["cpu"], -p["rss_mb"], p["pid"]))
    return out


def _fmt_uptime(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    if d:
        return "%dd %dh %dm" % (d, h, m)
    if h:
        return "%dh %dm" % (h, m)
    if m:
        return "%dm %ds" % (m, s)
    return "%ds" % s


RESOURCE_HISTORY_FILES = ("/root/resource-monitor.log.2", "/root/resource-monitor.log.1", "/root/resource-monitor.log")


def _ts_iso_utc(s):
    try:
        return calendar.timegm(time.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ"))
    except Exception:
        return None


def _num_or_none(v):
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return f if f == f else None
    except Exception:
        return None


def _history_events(samples, from_ts=None, to_ts=None):
    def in_range(t):
        return (from_ts is None or t >= from_ts) and (to_ts is None or t <= to_ts)
    raw = []
    # Reboots/boots registrados no sntp-sync.log
    for line in _read("/root/sntp-sync.log").splitlines():
        m = re.search(r"->\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+UTC", line)
        if not m:
            continue
        try:
            t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            continue
        if in_range(t):
            raw.append({"t": t, "t_end": t, "count": 1, "type": "reboot", "severity": "info",
                        "title": "Boot / reboot", "detail": "System started (SNTP synchronized)"})
    def add(t, typ, sev, title, detail):
        if in_range(t):
            raw.append({"t": t, "t_end": t, "count": 1, "type": typ, "severity": sev,
                        "title": title, "detail": detail})
    for s in samples:
        t = s["t"]
        mem = s.get("mem")
        avail = s.get("mem_avail_mb")
        if mem is not None and (mem >= 85.0 or (avail is not None and avail < 25.0)):
            sev = "crit" if (mem >= 92.0 or (avail is not None and avail < 12.0)) else "warn"
            detail = "RAM used %.1f%%" % mem + ((" · available %.1f MB" % avail) if avail is not None else "")
            add(t, "memoria", sev, "Memory pressure", detail)
        swap = s.get("swap")
        swap_mb = s.get("swap_used_mb")
        if swap is not None and (swap >= 30.0 or (swap_mb is not None and swap_mb >= 100.0)):
            sev = "crit" if (swap >= 60.0 or (swap_mb is not None and swap_mb >= 250.0)) else "warn"
            detail = "Swap used %.1f%%" % swap + ((" · %.1f MB" % swap_mb) if swap_mb is not None else "")
            add(t, "swap", sev, "Swap usage", detail)
        disk = s.get("disk")
        if disk is not None and disk >= 85.0:
            sev = "crit" if disk >= 92.0 else "warn"
            free_gb = s.get("disk_free_gb")
            detail = "Disk used %.1f%%" % disk + ((" · free %.2f GB" % free_gb) if free_gb is not None else "")
            add(t, "disco", sev, "Disk almost full", detail)
        cpu = s.get("cpu")
        if cpu is not None and cpu >= 90.0:
            add(t, "cpu", "warn", "High CPU", "CPU at %.1f%% (1 s sample)" % cpu)
        load = s.get("load")
        if load is not None and load >= 2.0:
            add(t, "carga", "warn", "High load", "Load average 1 min = %.2f" % load)
        temp = s.get("temp")
        if temp is not None and temp >= 70.0:
            sev = "crit" if temp >= 85.0 else "warn"
            add(t, "temperatura", sev, "High temperature", "CPU %.1f °C" % temp)
    # Group events of the same type (except reboot) into episodes within 1 h
    raw.sort(key=lambda e: (e["t"], e["type"]))
    events = []
    last = {}
    for e in raw:
        typ = e["type"]
        if typ != "reboot" and typ in last and (e["t"] - last[typ]["t_end"]) <= 3600:
            g = last[typ]
            g["t_end"] = e["t"]
            g["count"] += 1
            g["detail"] = e["detail"]
            if e["severity"] == "crit":
                g["severity"] = "crit"
            continue
        g = dict(e)
        events.append(g)
        last[typ] = g
    events.sort(key=lambda e: e["t"])
    return events


def _history_load(from_ts=None, to_ts=None):
    samples = {}
    files = []
    for path in RESOURCE_HISTORY_FILES:
        if not os.path.exists(path):
            continue
        files.append(path)
        try:
            with open(path, "r", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    t = _ts_iso_utc(e.get("t", ""))
                    if t is None:
                        continue
                    if from_ts is not None and t < from_ts:
                        continue
                    if to_ts is not None and t > to_ts:
                        continue
                    cpu = e.get("cpu") or {}
                    mem = e.get("mem") or {}
                    swap = e.get("swap") or {}
                    disk = e.get("disk") or {}
                    load = e.get("load") or []
                    load1 = _num_or_none(load[0]) if isinstance(load, list) and load else None
                    avail_kb = _num_or_none(mem.get("available_kb"))
                    swap_kb = _num_or_none(swap.get("used_kb"))
                    disk_free_kb = _num_or_none(disk.get("free_kb"))
                    samples[t] = {
                        "t": t,
                        "uptime_s": _num_or_none(e.get("uptime_s")),
                        "cpu": _num_or_none(cpu.get("total_pct")),
                        "mem": _num_or_none(mem.get("used_pct")),
                        "mem_avail_mb": round(avail_kb / 1024.0, 1) if avail_kb is not None else None,
                        "swap": _num_or_none(swap.get("used_pct")),
                        "swap_used_mb": round(swap_kb / 1024.0, 1) if swap_kb is not None else None,
                        "load": load1,
                        "disk": _num_or_none(disk.get("used_pct")),
                        "disk_free_gb": round(disk_free_kb / 1048576.0, 2) if disk_free_kb is not None else None,
                        "temp": _num_or_none(e.get("temp_c")),
                    }
        except Exception:
            pass
    ordered = sorted(samples.values(), key=lambda x: x["t"])
    keys = ["t", "uptime_s", "cpu", "mem", "mem_avail_mb", "swap", "swap_used_mb", "load", "disk", "disk_free_gb", "temp"]
    series = {k: [s.get(k) for s in ordered] for k in keys}
    events = _history_events(ordered, from_ts, to_ts)
    return {
        "ok": True, "generated": time.time(), "files": files, "count": len(ordered),
        "range": {"from": ordered[0]["t"] if ordered else None,
                  "to": ordered[-1]["t"] if ordered else None},
        "series": series, "events": events,
    }


def collect_status():
    now = time.time()
    overall_pct, delta_total = _cpu_percent()
    mem = _meminfo()
    mt = mem.get("MemTotal", 0)
    mf = mem.get("MemFree", 0)
    ma = mem.get("MemAvailable", mf)
    mb = mem.get("Buffers", 0)
    mc = mem.get("Cached", 0) + mem.get("SReclaimable", 0)
    used_kb = max(0, mt - ma)
    st = mem.get("SwapTotal", 0)
    sf = mem.get("SwapFree", 0)
    su = max(0, st - sf)
    try:
        sv = os.statvfs("/")
        d_total = sv.f_blocks * sv.f_frsize
        d_free = sv.f_bavail * sv.f_frsize
        d_used = max(0, d_total - d_free)
    except Exception:
        d_total = d_used = d_free = 0
    try:
        up_s = float(_read("/proc/uptime").split()[0])
    except Exception:
        up_s = 0.0
    la = _read("/proc/loadavg").split()
    load = []
    for x in la[:3]:
        try:
            load.append(float(x))
        except Exception:
            pass
    while len(load) < 3:
        load.append(0.0)
    tcp, udp = _parse_ports()
    try:
        b = batt.read_battery()
        b.pop("raw", None)
    except Exception as e:
        b = {"error": str(e)}
    cinfo = _cpu_info()
    processes = _processes(delta_total, mt)
    swap_devs = []
    for l in _read("/proc/swaps").splitlines()[1:]:
        p = l.split()
        if len(p) >= 3:
            swap_devs.append({"file": p[0], "size_mb": round(int(p[2]) / 1024.0, 1),
                              "used_mb": round(int(p[3]) / 1024.0, 1)})
    running = sum(1 for p in processes if p["state"] == "R")
    try:
        model = _read("/proc/device-tree/model").replace("\x00", " ").strip()
    except Exception:
        model = ""
    return {
        "hostname": HOSTNAME, "kernel": os.uname().release, "machine": os.uname().machine,
        "model": model,
        "time": now, "now": time.strftime("%Y-%m-%d %H:%M:%S"),
        "uptime_s": up_s, "uptime": _fmt_uptime(up_s), "load": load,
        "cpu": {"percent": round(overall_pct, 1), "model": cinfo.get("model"),
                "freq_mhz": cinfo.get("freq_mhz"), "cores": cinfo.get("cores"),
                "temp_c": _temp_c()},
        "memory": {"total_mb": round(mt / 1024.0, 1), "used_mb": round(used_kb / 1024.0, 1),
                   "available_mb": round(ma / 1024.0, 1), "free_mb": round(mf / 1024.0, 1),
                   "cache_mb": round((mb + mc) / 1024.0, 1),
                   "used_pct": round(used_kb / mt * 100.0, 1) if mt else 0.0},
        "swap": {"total_mb": round(st / 1024.0, 1), "used_mb": round(su / 1024.0, 1),
                 "free_mb": round(sf / 1024.0, 1),
                 "used_pct": round(su / st * 100.0, 1) if st else 0.0,
                 "devices": swap_devs},
        "disk": {"total_gb": round(d_total / 1073741824.0, 2),
                 "used_gb": round(d_used / 1073741824.0, 2),
                 "free_gb": round(d_free / 1073741824.0, 2),
                 "used_pct": round(d_used / d_total * 100.0, 1) if d_total else 0.0},
        "battery": b, "network": _network(), "services": _services(tcp, udp),
        "speedtest": _speed_view(),
        "processes": processes, "process_count": len(processes), "running": running,
        "protected_pids": [1, os.getpid()],
    }


def collect_status_cached(ttl=0.8):
    now = time.time()
    with _status_cache_lock:
        if _status_cache["data"] is not None and (now - _status_cache["t"]) < ttl:
            return _status_cache["data"]
    data = collect_status()
    with _status_cache_lock:
        _status_cache["t"] = time.time()
        _status_cache["data"] = data
    return data


class ShellSession:
    def __init__(self):
        self.id = os.urandom(8).hex()
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, 0x5414, struct.pack("HHHH", 34, 120, 0, 0))
        except Exception:
            pass
        env = os.environ.copy()
        env["TERM"] = "xterm"
        env["PS1"] = "cybook:\\w # "
        def _preexec():
            for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGHUP,
                        signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGPIPE):
                try:
                    signal.signal(sig, signal.SIG_DFL)
                except Exception:
                    pass
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except Exception:
                pass
        self.proc = subprocess.Popen(["/bin/sh", "-i"], stdin=slave, stdout=slave,
                                     stderr=slave, preexec_fn=_preexec, env=env,
                                     close_fds=True)
        os.close(slave)
        self.fd = master
        self.buf = bytearray()
        self.discarded = 0
        self.lock = threading.Lock()
        self.alive = True
        self.last_active = time.time()
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()

    def _reader(self):
        while self.alive:
            try:
                r, _, _ = select.select([self.fd], [], [], 0.25)
                if not r:
                    if self.proc.poll() is not None:
                        break
                    continue
                data = os.read(self.fd, 4096)
                if not data:
                    break
                with self.lock:
                    self.buf.extend(data)
                    if len(self.buf) > 200000:
                        drop = len(self.buf) - 150000
                        del self.buf[:drop]
                        self.discarded += drop
                    self.last_active = time.time()
            except Exception:
                break
        self.alive = False

    def read_since(self, offset):
        with self.lock:
            if offset < self.discarded:
                offset = self.discarded
            data = bytes(self.buf[offset - self.discarded:])
            new_off = self.discarded + len(self.buf)
            return data, new_off

    def write(self, data):
        if not self.alive:
            return False
        try:
            os.write(self.fd, data.encode() if isinstance(data, str) else data)
            self.last_active = time.time()
            return True
        except Exception:
            self.alive = False
            return False

    def close(self):
        self.alive = False
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGHUP)
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        try:
            os.close(self.fd)
        except Exception:
            pass


def _safe_path(p):
    if not p or "\x00" in p:
        raise ValueError("invalid path")
    rp = os.path.realpath(os.path.join("/", p))
    for d in FILE_DENY:
        if rp == d or rp.startswith(d + "/"):
            raise ValueError("path not allowed")
    return rp


def _list_dir(path):
    rp = _safe_path(path or "/")
    if not os.path.isdir(rp):
        raise FileNotFoundError("directory not found")
    entries = []
    for name in os.listdir(rp):
        full = os.path.join(rp, name)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        link = None
        typ = "file"
        size = st.st_size
        if stat.S_ISLNK(st.st_mode):
            link = os.readlink(full)
            try:
                stt = os.stat(full)
                typ = "dir" if stat.S_ISDIR(stt.st_mode) else "file"
                size = stt.st_size
            except OSError:
                typ = "link"
        elif stat.S_ISDIR(st.st_mode):
            typ = "dir"
            size = 0
        entries.append({"name": name, "path": full, "type": typ, "size": size,
                        "mtime": int(st.st_mtime), "mode": stat.filemode(st.st_mode),
                        "link": link, "deletable": _is_deletable_path(full)})
    entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"].lower()))
    parent = os.path.dirname(rp)
    if rp == "/":
        parent = None
    return {"path": rp, "parent": parent, "entries": entries}


def _run_system_action(action):
    time.sleep(0.8)
    try:
        with open("/root/system-action.log", "a") as f:
            f.write("%s portal action=%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), action))
        subprocess.Popen(["/root/system-action.sh", action],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        try:
            with open("/root/system-action.log", "a") as f:
                f.write("error running system-action: %r\n" % (e,))
        except Exception:
            pass


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cybook - Health Dashboard</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect x='3' y='9' width='23' height='14' rx='3' fill='%2339c177'/%3E%3Crect x='27' y='13' width='3' height='6' rx='1' fill='%23cbd8e6'/%3E%3C/svg%3E">
<style>
:root{color-scheme:dark;--bg:#0c1117;--card:#151d26;--card2:#111821;--line:#243140;--tx:#e7eef6;--mut:#8ba0b6;--dim:#65798d;--ok:#39c177;--warn:#f1a53a;--bad:#e5484d;--acc:#4cc9f0}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--acc);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1180px;margin:0 auto;padding:18px 16px 40px}
header{display:flex;flex-wrap:wrap;align-items:center;gap:10px 12px;margin-bottom:16px}
header h1{font-size:20px;margin:0;font-weight:700;letter-spacing:.2px}
header .sub{color:var(--mut);font-size:12px}
.spacer{flex:1}
button.btn{background:#1d2b3a;color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:6px 10px;cursor:pointer;font-size:12px}
button.btn:hover{background:#26384b}
button.btn.small{padding:3px 7px;font-size:11px;border-radius:6px}
button.btn.danger{border-color:#5b2528;color:#ffb3b6}
button.btn.danger:hover{background:#3a1c1f}
button.btn.warn{border-color:#5a4320;color:#ffd28a}
button.btn.warn:hover{background:#33291a}
button.btn:disabled{opacity:.35;cursor:not-allowed}
.grid{display:grid;grid-template-columns:repeat(12,1fr);gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;min-width:0}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.8px;color:var(--mut);margin:0 0 10px;font-weight:600;display:flex;align-items:center;gap:8px}
.col4{grid-column:span 4}.col6{grid-column:span 6}.col8{grid-column:span 8}.col12{grid-column:span 12}
@media(max-width:900px){.col4,.col6,.col8{grid-column:span 12}}
.big{font-size:34px;font-weight:700;line-height:1.1}
.row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.bar{height:10px;background:#0b1219;border:1px solid var(--line);border-radius:99px;overflow:hidden;margin:8px 0 6px}
.bar>i{display:block;height:100%;width:0;background:var(--ok);border-radius:99px;transition:width .5s,background .5s}
.det{display:flex;justify-content:space-between;gap:8px;color:var(--mut);font-size:12px;flex-wrap:wrap}
.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 10px;font-size:13px;margin-top:8px}
.kv .k{color:var(--mut)}
.kv>span:nth-child(even){min-width:0;overflow-wrap:anywhere}
.storblk{padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card2)}
.storblk+.storblk{margin-top:10px}
.storblk .subhead{display:flex;justify-content:space-between;align-items:baseline;gap:8px;font-weight:600;font-size:13px;margin-bottom:2px}
.storblk .big{font-size:28px}
.storblk .bar{margin:6px 0 5px}
.storblk .det{font-size:11.5px}
.batt{position:relative;width:76px;height:36px;border:2.5px solid #cbd8e6;border-radius:7px;padding:3px;flex:0 0 auto}
.batt:after{content:"";position:absolute;right:-8px;top:10px;width:5px;height:13px;background:#cbd8e6;border-radius:0 3px 3px 0}
.batt>i{display:block;height:100%;width:0;border-radius:3px;background:var(--ok);transition:width .5s,background .5s}
.bolt{font-size:20px;vertical-align:middle;margin-left:4px}
.pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut);white-space:nowrap}
.pill.ok{color:#9ff0c0;border-color:#1f5a3a;background:#0f2a1c}
.pill.off{color:#ffb3b6;border-color:#5b2528;background:#2a1315}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--bad);flex:0 0 auto;margin-top:4px}
.dot.ok{background:var(--ok);box-shadow:0 0 6px #39c177aa}
#services{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.svc{display:flex;gap:10px;align-items:flex-start;padding:9px 10px;border:1px solid var(--line);border-radius:10px;background:var(--card2);min-width:0}
@media(max-width:800px){#services{grid-template-columns:1fr}}
.svc .name{font-weight:600}
.svc .desc{color:var(--mut);font-size:12px}
.svc .hint{color:var(--dim);font-size:11px;font-family:ui-monospace,monospace;margin-top:2px}
.svc a{font-weight:600}
.svc-actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #1c2835;vertical-align:middle}
th{color:var(--mut);font-weight:600;text-transform:uppercase;font-size:10px;letter-spacing:.6px}
tbody tr:hover{background:#131c27}
td.cmd{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;max-width:430px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.tools{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
input[type=search],input[type=text]{background:#0d141c;border:1px solid var(--line);color:var(--tx);border-radius:8px;padding:6px 9px;font-size:12px;width:220px}
.muted{color:var(--mut)}.small{font-size:12px}
#toast{position:fixed;right:16px;bottom:16px;background:#1d2b3a;border:1px solid var(--line);color:var(--tx);padding:10px 14px;border-radius:10px;font-size:13px;opacity:0;transition:opacity .25s;pointer-events:none;max-width:360px;z-index:99}
#toast.show{opacity:1}
#toast.ok{border-color:#1f5a3a}#toast.err{border-color:#5b2528}
.live{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--ok);margin-right:6px;animation:pulse 1.6s infinite}
@keyframes pulse{0%{opacity:1}50%{opacity:.25}100%{opacity:1}}
.live.paused{animation:none;background:var(--dim)}
.htopcard{background:#070c11;border-color:#1b2a38}
.htopcard h2{color:#7fd1ae}
.htopcard table{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.htopcard th{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:#86a8b8;cursor:pointer;user-select:none;white-space:nowrap}
.htopcard th:hover{color:#e7eef6}
.htopcard th .arr{color:#4cc9f0;font-size:9px;margin-left:2px}
.htopcard td{padding:3px 6px;border-bottom:1px solid #101b25;white-space:nowrap}
.htopcard td.cmd{max-width:380px}
.htopcard tbody tr:hover{background:#0e1a24}
.meter{position:relative;height:15px;min-width:72px;background:#0a1219;border:1px solid #1a2a38;border-radius:3px;overflow:hidden}
.mfill{position:absolute;left:0;top:0;bottom:0;background:rgba(76,201,240,.35);z-index:0}
.mtxt{position:relative;z-index:1;padding:0 4px;font-size:11px;line-height:13px;display:block;text-align:right}
.st-R{color:#39c177;font-weight:700}.st-S{color:#4cc9f0}.st-D{color:#f1a53a}.st-Z{color:#e5484d;font-weight:700}.st-T{color:#b48ef0}
.term{background:#05090d;border:1px solid #1b2a38;border-radius:10px;padding:10px 12px;height:340px;overflow:auto;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;line-height:1.45;color:#d5e6f2;white-space:pre-wrap;word-break:break-word;margin:0}
.shellform{display:flex;align-items:center;gap:8px;margin-top:8px;background:#05090d;border:1px solid #1b2a38;border-radius:10px;padding:6px 10px}
.shellform .prompt{color:#39c177;font-family:ui-monospace,monospace}
.shellform input{flex:1;background:transparent;border:0;outline:none;color:#e7eef6;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;width:auto;padding:4px 2px}
.shellbar{display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap}
.filetools input.pathin{flex:1;min-width:200px;font-family:ui-monospace,monospace}
.filetable td.name a{color:#e7eef6;cursor:pointer;font-weight:500}
.filetable td.name a:hover{color:#4cc9f0}
.filetable td{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.filetable td.act{white-space:nowrap}
.filetable tr.dir td.name{color:#7fd1ae}
.icon{margin-right:6px;opacity:.85}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px 0;border-bottom:1px solid var(--line);padding-bottom:0}
.tabbtn{background:transparent;color:var(--mut);border:1px solid transparent;border-bottom:none;border-radius:9px 9px 0 0;padding:8px 14px;cursor:pointer;font-size:13px;font-weight:600;margin-bottom:-1px}
.tabbtn:hover{color:var(--tx);background:#16222f}
.tabbtn.active{color:var(--tx);background:var(--card);border-color:var(--line);border-bottom-color:var(--card)}
.tabpanel{display:none}
.tabpanel.active{display:block}
.tabpanel > .card{margin-bottom:0}

/* ---------- History ---------- */
.histfilters{gap:10px}
.histfilters label{display:flex;align-items:center;gap:5px;color:var(--mut);font-size:12px}
input[type=datetime-local]{background:#0d141c;border:1px solid var(--line);color:var(--tx);border-radius:8px;padding:5px 7px;font-size:12px}
.histloading{display:none;flex-direction:column;align-items:center;justify-content:center;padding:26px 10px;gap:8px}
.dog-spinner{position:relative;width:132px;height:132px;display:flex;align-items:center;justify-content:center}
.dog-spinner:before{content:"";position:absolute;inset:8px;border:2px dashed #2b4052;border-radius:50%}
.dog-orbit{position:absolute;inset:0;animation:dog-orbit 1.25s linear infinite}
.dog-pose{position:absolute;left:50%;top:-3px;width:102px;margin-left:-51px;animation:dog-bob .22s ease-in-out infinite alternate;transform-origin:50% 60%}
.dog-svg{width:100%;height:auto;display:block;overflow:visible}
.dog-leg{transform-box:fill-box;transform-origin:50% 8%;animation:dog-leg-a .2s linear infinite alternate}
.dog-leg-b{animation-name:dog-leg-b}
.dog-tail{transform-box:fill-box;transform-origin:95% 85%;animation:dog-tail .18s ease-in-out infinite alternate}
@keyframes dog-orbit{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
@keyframes dog-bob{from{transform:translateY(0) rotate(-4deg)}to{transform:translateY(-3px) rotate(4deg)}}
@keyframes dog-leg-a{from{transform:rotate(-24deg)}to{transform:rotate(24deg)}}
@keyframes dog-leg-b{from{transform:rotate(24deg)}to{transform:rotate(-24deg)}}
@keyframes dog-tail{from{transform:rotate(-14deg)}to{transform:rotate(20deg)}}
.dog-caption{color:var(--mut);font-size:12px;text-align:center}
.hist-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
#histCharts .chartbox:last-child:nth-child(odd){grid-column:1/-1}
@media(max-width:900px){.hist-grid{grid-template-columns:1fr}}
.chartbox{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:10px 12px;min-width:0}
.chartbox h3{margin:0 0 6px;font-size:12px;color:var(--mut);font-weight:600;display:flex;justify-content:space-between;gap:8px}
.chartbox h3 span{color:var(--dim);font-weight:400}
canvas.chart{width:100%;height:190px;display:block;cursor:crosshair}
.hist-events-wrap{margin-top:14px;border-top:1px solid var(--line);padding-top:10px}
.hist-events-wrap h3{margin:0 0 8px;font-size:12px;color:var(--mut);font-weight:600}
.hist-ev-strip{position:relative;height:26px;background:#0b1219;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;overflow:hidden}
.hist-ev-mark{position:absolute;top:50%;width:9px;height:9px;margin:-4.5px 0 0 -4.5px;border-radius:2px;transform:rotate(45deg);cursor:help;border:1px solid #ffffff55;z-index:2}
.ev-reboot{background:#4cc9f0}.ev-memoria,.ev-swap{background:#f1a53a}.ev-disco,.ev-cpu{background:#e5484d}.ev-carga{background:#c06cf0}.ev-temperatura{background:#ff8a65}
.hist-legend{display:flex;gap:12px;flex-wrap:wrap;font-size:11px;color:var(--mut);margin-bottom:6px}
.hist-legend i{display:inline-block;width:8px;height:8px;margin-right:4px;border-radius:2px;transform:rotate(45deg)}
.hist-events{max-height:180px;overflow:auto;border:1px solid var(--line);border-radius:10px;background:var(--card2)}
.hist-ev-row{display:flex;gap:8px;padding:6px 9px;border-bottom:1px solid #172431;font-size:12px;align-items:baseline;flex-wrap:wrap}
.hist-ev-row:last-child{border-bottom:none}
.hist-ev-row .etime{color:var(--dim);font-family:ui-monospace,Menlo,monospace;white-space:nowrap}
.hist-ev-row .etitle{font-weight:600}
.hist-ev-row .edetail{color:var(--mut)}
.chart-tip{position:fixed;display:none;background:#0b131c;border:1px solid #30465a;border-radius:8px;padding:7px 9px;font-size:12px;color:var(--tx);pointer-events:none;z-index:200;box-shadow:0 6px 20px #0009;max-width:300px}
/* ---------- Polish v2 ---------- */
:focus-visible{outline:2px solid var(--acc);outline-offset:2px;border-radius:6px}
.big,.det,.kv,.num,td.num,.mtxt,.pill,.svc .hint{font-variant-numeric:tabular-nums}
button.btn{display:inline-flex;align-items:center;justify-content:center;gap:5px;min-height:28px;font-size:12.5px;line-height:1.2;white-space:nowrap}
button.btn.small{min-height:26px;font-size:11.5px;padding:4px 9px}
button.btn.primary{background:#1f5a3a;border-color:#2c7a50;color:#d9ffe9}
button.btn.primary:hover{background:#256b45}
button.btn.danger.solid{background:#5b1d20;border-color:#8a2c30;color:#ffd7d9}
button.btn.danger.solid:hover{background:#6e2428}
.iconbtn{padding:4px 9px;font-weight:700;letter-spacing:1px;line-height:1}
.pill.warn{color:#ffd28a;border-color:#5a4320;background:#2c2111}
.head-title{flex:1 1 260px;min-width:0}
.head-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.svc .name.plain{color:var(--tx);cursor:default}
.svc.busy{opacity:.72}
.svc .btn:disabled{opacity:.45}
.menu{position:fixed;z-index:260;min-width:185px;max-width:min(260px,calc(100vw - 16px));background:#0f1720;border:1px solid #30465a;border-radius:10px;padding:5px;box-shadow:0 14px 36px #000b;display:flex;flex-direction:column;gap:2px}
.menu button,.menu a{background:transparent;border:0;color:var(--tx);text-align:left;padding:9px 10px;border-radius:7px;font-size:12.5px;cursor:pointer;text-decoration:none;display:flex;align-items:center;gap:8px;width:100%;font-family:inherit}
.menu button:hover,.menu a:hover{background:#1b2b3a;text-decoration:none}
.menu .danger{color:#ffb3b6}
.menu .danger:hover{background:#3a1c1f}
.menu .menu-note{color:var(--mut);font-size:11.5px;padding:7px 10px;line-height:1.35}
.modal-back{position:fixed;inset:0;background:#000b;backdrop-filter:blur(2px);z-index:300;display:none;align-items:center;justify-content:center;padding:16px}
.modal-back.show{display:flex}
.modal{background:var(--card);border:1px solid var(--line);border-radius:14px;max-width:440px;width:100%;padding:18px;box-shadow:0 22px 55px #000d}
.modal h3{margin:0 0 8px;font-size:16px;line-height:1.3}
.modal .mbody{color:var(--mut);font-size:13px;line-height:1.5;white-space:pre-line;margin-bottom:12px;overflow-wrap:anywhere}
.modal .mbody b{color:var(--tx)}
.modal input{width:100%;margin:0 0 12px;font-size:13px;padding:8px 10px}
.modal .mactions{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
.crumb{display:flex;gap:0;align-items:center;flex-wrap:wrap;margin:0 0 10px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:var(--mut)}
.crumb button{background:transparent;border:0;color:var(--acc);cursor:pointer;padding:3px 2px;border-radius:5px;font:inherit}
.crumb button:hover{background:#16222f;text-decoration:underline}
.crumb .sep{color:var(--dim);padding:0 1px}
.crumb .cur{color:var(--tx);padding:3px 2px}
.state-legend{display:inline-flex;gap:8px;flex-wrap:wrap;align-items:center}
.state-legend code{font-family:ui-monospace,Menlo,monospace;color:var(--tx);font-size:11px}
.shellnote{color:var(--mut);font-size:11.5px;margin:-2px 0 8px;line-height:1.4}
.shellnote b{color:#ffd28a;font-weight:600}
.term{height:clamp(240px,46vh,380px)}
.htopcard th[data-sort]{cursor:pointer;user-select:none}
.htopcard th[aria-sort="descending"]::after{content:"▼";color:var(--acc);font-size:9px;margin-left:4px}
.htopcard th[aria-sort="ascending"]::after{content:"▲";color:var(--acc);font-size:9px;margin-left:4px}
#filescard.dragover{outline:2px dashed var(--acc);outline-offset:-6px}
.filetable td.name{overflow-wrap:anywhere}
.hist-ev-mark.cluster{border-radius:50%;transform:none;width:12px;height:12px;margin:-6px 0 0 -6px;display:flex;align-items:center;justify-content:center;font:700 8px/1 ui-monospace,monospace;color:#08111a;border:1px solid #ffffff77}
.hist-ev-row{cursor:pointer;border-radius:6px}
.hist-ev-row:hover{background:#152130}
.hist-ev-row.selected{background:#182a3a;outline:1px solid #30465a}
.hist-ev-row:focus-visible{background:#182a3a}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
canvas.chart{touch-action:pan-y}

@media(max-width:1000px){
  .col4,.col6,.col8{grid-column:span 6}
  #services{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:900px){.hist-grid{grid-template-columns:1fr}}
@media(max-width:700px){
  .filetable,.filetable tbody{display:block;width:100%}
  .filetable thead{display:none}
  .filetable tr{display:grid;grid-template-columns:1fr 1fr;gap:3px 10px;border:1px solid var(--line);border-radius:10px;padding:9px 11px;margin-bottom:8px;background:var(--card2)}
  .filetable td{display:flex;flex-direction:column;align-items:flex-start;justify-content:flex-start;gap:1px;border:0;padding:2px 0;min-width:0;font-size:11px;overflow-wrap:anywhere;text-align:left}
  .filetable td::before{content:attr(data-label);color:var(--mut);font-size:10px;text-transform:uppercase;letter-spacing:.5px;flex:0 0 auto}
  .filetable td.name{grid-column:1/-1;display:block;font-size:12.5px;padding-bottom:4px;border-bottom:1px solid #1c2835;margin-bottom:2px}
  .filetable td.name::before{display:block;margin-bottom:2px}
  .filetable td.act{grid-column:1/-1;align-items:flex-end;border-top:1px solid #1c2835;padding-top:5px;margin-top:2px}
  .filetable td.act::before{content:""}
}
@media(max-width:1024px){
  .htopcard .tablewrap{overflow:visible}
  .htopcard table,.htopcard tbody{display:block;width:100%}
  .htopcard thead{display:none}
  .htopcard tbody tr{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px;border:1px solid #1b2a38;border-radius:10px;padding:9px 11px;margin-bottom:8px;background:#0a131b}
  .htopcard td{display:flex;justify-content:space-between;align-items:center;gap:8px;border:0;padding:2px 0;white-space:normal;min-width:0}
  .htopcard td::before{content:attr(data-label);color:#86a8b8;font-size:10px;letter-spacing:.5px;text-transform:uppercase;flex:0 0 auto}
  .htopcard td.cmd{order:-1;grid-column:1/-1;display:block;white-space:normal;word-break:break-word;overflow-wrap:anywhere;max-width:none;font-size:11.5px;padding:0 0 4px;border-bottom:1px solid #101b25;margin-bottom:2px}
  .htopcard td.cmd::before{display:block;margin-bottom:2px}
  .htopcard td.act{grid-column:1/-1;justify-content:flex-end;padding-top:4px;border-top:1px solid #101b25;margin-top:2px}
  .htopcard td.act::before{content:""}
  .htopcard td .meter{width:110px;min-width:90px}
}
@media(max-width:620px){
  .wrap{padding:14px 12px 36px}
  .col4,.col6,.col8{grid-column:span 12}
  #services{grid-template-columns:1fr}
  header{gap:8px 10px;margin-bottom:12px}
  header h1{font-size:18px}
  .head-title{flex-basis:100%}
  .head-actions{width:100%;justify-content:flex-start;gap:6px}
  .head-actions .spacer{display:none}
  button.btn{min-height:34px;font-size:12.5px}
  button.btn.small{min-height:32px;font-size:12px;padding:5px 10px}
  .tabs{flex-wrap:nowrap;overflow-x:auto;gap:2px;scrollbar-width:none;-webkit-overflow-scrolling:touch;padding-bottom:0}
  .tabs::-webkit-scrollbar{display:none}
  .tabbtn{flex:0 0 auto;padding:8px 8px;font-size:12px;white-space:nowrap}
  .tools{gap:6px}
  .filetools input.pathin{flex:1 1 100%;min-width:0}
  .histfilters label{flex:1 1 100%;justify-content:space-between}
  .histfilters input[type=datetime-local]{flex:1;min-width:0}
  .term{height:clamp(220px,42vh,340px)}
  .card{padding:13px 13px}
  .card h2{flex-wrap:wrap;align-items:baseline;gap:2px 8px}
  .svc{padding:10px}
}
</style></head><body>
<div class="wrap">
<header>
  <div class="head-title"><h1>Cybook <span class="muted">·</span> Health Dashboard</h1>
  <div class="sub"><span class="live" id="livedot"></span><span id="hostline">--</span></div></div>
  <div class="head-actions">
    <span class="pill" id="upd">--</span>
    <button class="btn" id="btnPause">Pause</button>
    <button class="btn" id="btnRefresh">Refresh</button>
    <button class="btn" id="btnPower" aria-haspopup="menu" title="Power options">Power ▾</button>
  </div>
</header>

<nav class="tabs" id="tabs" role="tablist" aria-label="Portal sections">
  <button class="tabbtn active" id="tabbtn-dashboard" role="tab" aria-selected="true" aria-controls="tab-dashboard" data-tab="dashboard">Dashboard</button>
  <button class="tabbtn" id="tabbtn-processes" role="tab" aria-selected="false" aria-controls="tab-processes" data-tab="processes">Processes</button>
  <button class="tabbtn" id="tabbtn-shell" role="tab" aria-selected="false" aria-controls="tab-shell" data-tab="shell">Shell</button>
  <button class="tabbtn" id="tabbtn-files" role="tab" aria-selected="false" aria-controls="tab-files" data-tab="files">Files</button>
  <button class="tabbtn" id="tabbtn-history" role="tab" aria-selected="false" aria-controls="tab-history" data-tab="history">History</button>
</nav>

<div id="tab-dashboard" class="tabpanel active" role="tabpanel" aria-labelledby="tabbtn-dashboard">
<div class="grid">
  <section class="card col4">
    <h2>Battery</h2>
    <div class="row">
      <div class="batt"><i id="battlvl"></i></div>
      <div><span class="big" id="battpct">--</span><span class="big">%</span><span class="bolt" id="bolt"></span>
      <div class="muted small" id="battstatus">--</div></div>
    </div>
    <div class="kv">
      <span class="k">Voltage</span><span id="battvolt">--</span>
      <span class="k">Current</span><span id="battcurr">--</span>
      <span class="k">Health</span><span id="batthealth">--</span>
      <span class="k">USB</span><span id="battusb">--</span>
    </div>
  </section>

  <section class="card col4">
    <h2>Processing (CPU)</h2>
    <div class="row"><div class="big" id="cpupct">--%</div>
      <div class="muted small" id="cpumodel">--</div></div>
    <div class="bar"><i id="cpubar"></i></div>
    <div class="det"><span>Load <b id="loadavg">--</b></span><span id="cputemp">Temp --</span></div>
    <div class="det"><span>Freq <b id="cpufreq">--</b></span><span id="cpuinfo2">1 core</span></div>
  </section>

  <section class="card col4">
    <h2>Memory (RAM)</h2>
    <div class="row"><div class="big" id="mempct">--%</div><div class="muted small" id="memused">--</div></div>
    <div class="bar"><i id="membar"></i></div>
    <div class="det"><span>Available <b id="memavail">--</b></span><span>Free <b id="memfree">--</b></span></div>
    <div class="det"><span>Cache/Buffers <b id="memcache">--</b></span></div>
  </section>

  <section class="card col4">
    <h2>Storage</h2>
    <div class="storblk">
      <div class="subhead"><span>Swap</span><span class="muted small" id="swapused">--</span></div>
      <div class="row"><div class="big" id="swappct">--%</div></div>
      <div class="bar"><i id="swapbar"></i></div>
      <div class="det"><span id="swapdev">--</span></div>
    </div>
    <div class="storblk">
      <div class="subhead"><span>Disk (SD)</span><span class="muted small" id="diskused">--</span></div>
      <div class="row"><div class="big" id="diskpct">--%</div></div>
      <div class="bar"><i id="diskbar"></i></div>
      <div class="det"><span>Total <b id="disktotal">--</b></span><span>Free <b id="diskfree">--</b></span></div>
    </div>
  </section>

  <section class="card col4">
    <h2>Network</h2>
    <div class="kv">
      <span class="k">Interface</span><span id="netif">--</span>
      <span class="k">IP</span><span id="netip">--</span>
      <span class="k">Wi-Fi</span><span id="netssid">--</span>
      <span class="k">Channel</span><span id="netfreq">--</span>
      <span class="k">Signal</span><span id="signal">--</span>
      <span class="k">RX</span><span id="rxrate">--</span>
      <span class="k">TX</span><span id="txrate">--</span>
      <span class="k">Internet</span><span id="speedout">--</span>
    </div>
    <div class="tools" style="margin-top:10px;margin-bottom:0">
      <button class="btn small" id="btnSpeed">Run speed test</button>
      <span class="muted small" id="speedmeta"></span>
    </div>
  </section>

  <section class="card col4">
    <h2>System</h2>
    <div class="kv">
      <span class="k">Model</span><span id="sysmodel">--</span>
      <span class="k">Hostname</span><span id="syshost">--</span>
      <span class="k">Uptime</span><span id="uptime">--</span>
      <span class="k">Kernel</span><span id="kernel">--</span>
      <span class="k">Services</span><span id="sysservices">--</span>
      <span class="k">Processes</span><span id="sysprocs">--</span>
      <span class="k">Now</span><span id="nowtime">--</span>
    </div>
  </section>

  <section class="card col12">
    <h2>Services</h2>
    <div id="services"></div>
  </section>

</div>
</div>

<div id="tab-processes" class="tabpanel" role="tabpanel" aria-labelledby="tabbtn-processes">
  <section class="card col12 htopcard" id="proccard">
    <h2>Processes <span class="muted small" id="procsummary"></span></h2>
    <div class="tools">
      <input type="search" id="filter" placeholder="Filter by name, user or PID..." aria-label="Filter processes">
      <span class="muted small">htop style · click, or focus and press Enter, on a column header to sort · PID 1 and this dashboard are protected</span>
      <span class="state-legend muted small" aria-label="Process states">
        <span><code class="st-R">R</code> running</span><span><code class="st-S">S</code> sleeping</span>
        <span><code class="st-D">D</code> disk wait</span><span><code class="st-Z">Z</code> zombie</span><span><code class="st-T">T</code> stopped</span>
      </span>
    </div>
    <div class="tablewrap" style="overflow-x:auto">
      <table>
        <thead><tr>
          <th data-sort="pid" tabindex="0">PID</th><th data-sort="user" tabindex="0">USER</th><th data-sort="nice" tabindex="0">NI</th>
          <th data-sort="virt" tabindex="0">VIRT</th><th data-sort="rss" tabindex="0">RES</th><th data-sort="state" tabindex="0">S</th>
          <th data-sort="cpu" tabindex="0">CPU%</th><th data-sort="mem" tabindex="0">MEM%</th><th data-sort="time" tabindex="0">TIME+</th>
          <th data-sort="cmd" tabindex="0">COMMAND</th><th>ACTIONS</th>
        </tr></thead>
        <tbody id="proctbody"></tbody>
      </table>
    </div>
  </section>
</div>

<div id="tab-shell" class="tabpanel" role="tabpanel" aria-labelledby="tabbtn-shell">
  <section class="card col12" id="shellcard">
    <h2>Virtual shell <span class="muted small" id="shellstatus"></span></h2>
    <div class="shellnote">Runs as <b>root</b> on the Cybook. The session opens on demand and closes automatically after 15 min idle (max 5 sessions).</div>
    <div class="shellbar">
      <button class="btn small primary" id="btnShellConnect">Connect</button>
      <button class="btn small" id="btnShellCtrlC">Ctrl+C</button>
      <button class="btn small" id="btnShellClear">Clear</button>
      <button class="btn small danger" id="btnShellClose">Close</button>
    </div>
    <pre id="shellout" class="term" aria-label="Shell output"></pre>
    <form id="shellform" class="shellform" autocomplete="off">
      <span class="prompt">#</span>
      <input id="shellinput" type="text" autocomplete="off" spellcheck="false" placeholder="Command (root shell)" aria-label="Shell command">
    </form>
  </section>

</div>

<div id="tab-files" class="tabpanel" role="tabpanel" aria-labelledby="tabbtn-files">
  <section class="card col12" id="filescard">
    <h2>Files <span class="muted small" id="filesinfo"></span></h2>
    <nav id="filescrumb" class="crumb" aria-label="Current path"></nav>
    <div class="tools filetools">
      <button class="btn small" id="btnFilesUp">↑ Up</button>
      <input type="text" id="filespath" class="pathin" spellcheck="false" placeholder="/" aria-label="Path">
      <button class="btn small" id="btnFilesGo">Go</button>
      <button class="btn small" id="btnFilesRefresh">Refresh</button>
      <button class="btn small" id="btnFilesMkdir">New folder</button>
      <button class="btn small" id="btnFilesUpload">Upload file</button>
      <input type="file" id="filesup" multiple style="display:none">
      <span class="muted small" id="filesstatus"></span>
    </div>
    <div class="tablewrap" style="overflow-x:auto">
      <table class="filetable">
        <thead><tr><th>Name</th><th>Size</th><th>Modified</th><th>Permissions</th><th>Actions</th></tr></thead>
        <tbody id="filestbody"></tbody>
      </table>
    </div>
  </section>
</div>

<div id="tab-history" class="tabpanel" role="tabpanel" aria-labelledby="tabbtn-history">
  <section class="card col12">
    <h2>History <span class="muted small" id="histmeta"></span></h2>
    <div class="tools histfilters">
      <label>From <input type="datetime-local" id="histFrom" step="60"></label>
      <label>To <input type="datetime-local" id="histTo" step="60"></label>
      <button class="btn small" id="btnHistApply">Apply filter</button>
      <button class="btn small" id="btnHistReset">Full range</button>
      <button class="btn small" id="btnHistReload">Reload data</button>
      <button class="btn small" id="btnHistCsv">Export CSV</button>
      <span class="muted small" id="histstatus"></span>
    </div>
    <div id="histLoading" class="histloading">
      <div class="dog-spinner" aria-hidden="true">
        <div class="dog-orbit"><div class="dog-pose">
          <svg viewBox="0 0 160 100" class="dog-svg" aria-hidden="true">
            <path class="dog-tail" d="M29 43 Q12 32 16 19 Q19 14 24 19 Q21 32 35 41 Z" fill="#7c8996" stroke="#e7eef6" stroke-width="2"/>
            <g class="dog-leg"><rect x="45" y="62" width="11" height="27" rx="5" fill="#6d7a87"/><ellipse cx="50" cy="89" rx="8" ry="4" fill="#3c454f"/></g>
            <g class="dog-leg dog-leg-b"><rect x="61" y="64" width="11" height="25" rx="5" fill="#7f8c99"/><ellipse cx="66" cy="89" rx="8" ry="4" fill="#3c454f"/></g>
            <ellipse cx="72" cy="52" rx="45" ry="23" fill="#9daab7"/>
            <path d="M44 36 Q74 22 104 38 Q101 54 72 58 Q46 55 44 36 Z" fill="#566371" opacity=".85"/>
            <ellipse cx="75" cy="64" rx="31" ry="9" fill="#d3dbe3" opacity=".75"/>
            <g class="dog-leg dog-leg-b"><rect x="93" y="63" width="11" height="26" rx="5" fill="#7f8c99"/><ellipse cx="98" cy="89" rx="8" ry="4" fill="#3c454f"/></g>
            <g class="dog-leg"><rect x="108" y="62" width="11" height="27" rx="5" fill="#6d7a87"/><ellipse cx="113" cy="89" rx="8" ry="4" fill="#3c454f"/></g>
            <path d="M98 50 Q107 57 117 53" stroke="#4cc9f0" stroke-width="4" fill="none" stroke-linecap="round"/>
            <path d="M112 26 L116 8 L128 23 Z" fill="#596673"/>
            <circle cx="123" cy="36" r="18" fill="#a7b4c0"/>
            <path d="M113 30 Q119 25 126 30" stroke="#f1f5f9" stroke-width="4" fill="none" stroke-linecap="round"/>
            <circle cx="126" cy="35" r="2.6" fill="#1b222b"/>
            <ellipse cx="137" cy="44" rx="12" ry="9" fill="#dce4ec"/>
            <path d="M130 49 Q133 63 140 67 Q146 58 144 47 Z" fill="#eef3f8"/>
            <ellipse cx="148" cy="40" rx="4.5" ry="3.5" fill="#1b222b"/>
            <path d="M132 52 Q138 55 143 52" stroke="#333d47" stroke-width="1.5" fill="none"/>
          </svg>
        </div></div>
      </div>
      <div class="dog-caption">Loading history... the mini schnauzer is chasing its own tail!</div>
    </div>
    <div id="histEmpty" class="muted" style="display:none;padding:18px 0">No data.</div>
    <div id="histContent" style="display:none">
      <div id="histCharts" class="hist-grid"></div>
      <div class="hist-events-wrap">
        <h3>Events and alerts</h3>
        <div id="histEventLegend" class="hist-legend"></div>
        <div id="histEventStrip" class="hist-ev-strip"></div>
        <div id="histEvents" class="hist-events"></div>
      </div>
    </div>
  </section>
</div>
<div id="histTip" class="chart-tip"></div>
</div>
<div id="toast"></div>
<div id="modalBack" class="modal-back" role="dialog" aria-modal="true" aria-labelledby="modalTitle" aria-hidden="true">
  <div class="modal">
    <h3 id="modalTitle"></h3>
    <div id="modalBody" class="mbody"></div>
    <input id="modalInput" type="text" autocomplete="off" spellcheck="false" style="display:none">
    <div class="mactions">
      <button class="btn" id="modalCancel" type="button">Cancel</button>
      <button class="btn primary" id="modalOk" type="button">Confirm</button>
    </div>
  </div>
</div>
<script>
const byId = id => document.getElementById(id);
const REFRESH_MS = (()=>{ const v=Number(new URLSearchParams(location.search).get("refresh")); return Number.isFinite(v)&&v>=1&&v<=60 ? Math.round(v*1000) : 4000; })();
let paused = false;
let loading = false;
let lastData = null;
let sortKey = "cpu", sortDir = -1;
const procRows = new Map();
const svcEls = new Map();
let svcBusy = new Set();
let openMenuEl = null;
let procHover = false;
let procFocus = false;
let histSelectedEvent = null;

function escHtml(v){ return String(v==null?"":v).replace(/[&<>"]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c])); }
function postHeaders(json){
  return json ? {"Content-Type":"application/json","X-Requested-With":"cybook-portal"} : {"X-Requested-With":"cybook-portal"};
}
function apiPost(path, body){
  const hasBody = body !== undefined && body !== null;
  return fetch(path,{method:"POST",headers:postHeaders(hasBody),body:hasBody?JSON.stringify(body):undefined});
}
function fmtClock(ts){ return new Date(ts*1000).toLocaleTimeString(); }

// ---------- Floating menu ----------
function closeMenu(){
  if(openMenuEl){ openMenuEl.remove(); openMenuEl=null; }
}
function showMenu(anchor, items){
  closeMenu();
  const m=document.createElement("div"); m.className="menu"; m.setAttribute("role","menu");
  for(const it of items){
    if(it.sep){ const sp=document.createElement("div"); sp.style.cssText="height:1px;background:var(--line);margin:4px 2px"; m.appendChild(sp); continue; }
    if(it.note){ const nt=document.createElement("div"); nt.className="menu-note"; nt.textContent=it.note; m.appendChild(nt); continue; }
    if(it.href){
      const a=document.createElement("a"); a.href=it.href; a.textContent=it.label; a.setAttribute("role","menuitem");
      if(it.download) a.setAttribute("download","");
      if(it.target) a.target=it.target, a.rel="noopener";
      a.onclick=()=>{ closeMenu(); };
      m.appendChild(a); continue;
    }
    const b=document.createElement("button"); b.type="button"; b.textContent=it.label; b.setAttribute("role","menuitem");
    if(it.danger) b.className="danger";
    b.onclick=()=>{ closeMenu(); it.onClick(); };
    m.appendChild(b);
  }
  document.body.appendChild(m);
  const r=anchor.getBoundingClientRect();
  const mw=m.offsetWidth, mh=m.offsetHeight;
  let left=Math.max(8, Math.min(innerWidth-mw-8, r.right-mw));
  let top=r.bottom+6;
  if(top+mh>innerHeight-8) top=Math.max(8, r.top-mh-6);
  m.style.left=left+"px"; m.style.top=top+"px";
  openMenuEl=m;
  const first=m.querySelector("button,a"); if(first) first.focus();
}
document.addEventListener("pointerdown", e=>{
  if(openMenuEl && !openMenuEl.contains(e.target) && !(e.target.closest && e.target.closest("[data-menu-trigger]"))) closeMenu();
}, true);
window.addEventListener("resize", closeMenu);
window.addEventListener("scroll", closeMenu, true);

// ---------- Modal dialogs ----------
function uiDialog(opts){
  return new Promise(resolve=>{
    const back=byId("modalBack"), title=byId("modalTitle"), body=byId("modalBody"),
          input=byId("modalInput"), ok=byId("modalOk"), cancel=byId("modalCancel");
    title.textContent = opts.title || "Confirm";
    body.innerHTML = opts.html || "";
    const needInput = !!(opts.prompt || opts.requireText || opts.input);
    input.style.display = needInput ? "block" : "none";
    input.value = "";
    input.placeholder = opts.placeholder || "";
    ok.textContent = opts.okLabel || "Confirm";
    ok.className = "btn " + (opts.danger ? "danger solid" : "primary");
    cancel.textContent = opts.cancelLabel || "Cancel";
    let done=false;
    const validate=()=>{
      if(opts.requireText) ok.disabled = input.value.trim() !== opts.requireText;
      else ok.disabled = false;
    };
    validate();
    const cleanup=()=>{
      back.classList.remove("show"); back.setAttribute("aria-hidden","true");
      ok.onclick=null; cancel.onclick=null; input.oninput=null; input.onkeydown=null; back.onpointerdown=null; back.onkeydown=null;
    };
    const finish=(v)=>{ if(done) return; done=true; cleanup(); resolve(v); };
    ok.onclick=()=>{ if(ok.disabled) return; finish(opts.prompt ? (input.value.trim() || null) : true); };
    cancel.onclick=()=>finish(null);
    input.oninput=validate;
    input.onkeydown=(e)=>{
      if(e.key==="Enter"){ e.preventDefault(); if(!ok.disabled) ok.click(); }
    };
    back.onkeydown=(e)=>{ if(e.key==="Escape"){ e.preventDefault(); finish(null); } };
    back.onpointerdown=(e)=>{ if(e.target===back) finish(null); };
    back.classList.add("show"); back.setAttribute("aria-hidden","false");
    setTimeout(()=>{ if(needInput) input.focus(); else ok.focus(); }, 30);
  });
}
function uiConfirm(html, opts){ return uiDialog(Object.assign({html:html||""}, opts||{})).then(v=>v!==null && v!==false); }
function uiPrompt(title, body, placeholder, okLabel){
  return uiDialog({title:title, html:body||"", prompt:true, placeholder:placeholder||"", okLabel:okLabel||"Create"});
}

function fmtMB(v){ if(v>=1024) return (v/1024).toFixed(2)+" GB"; return Math.round(v)+" MB"; }
function colorFor(pct, invert){
  if(!invert) return pct>=80? "var(--bad)" : pct>=50? "var(--warn)" : "var(--ok)";
  if(pct>=85) return "var(--bad)";
  if(pct>=75) return "var(--warn)";
  return "var(--ok)";
}
function toast(msg, ok){
  const t=byId("toast"); t.textContent=msg; t.className="show "+(ok?"ok":"err");
  clearTimeout(window._toastT); window._toastT=setTimeout(()=>{t.className="";},3500);
}
function setBar(el, pct, color){ el.style.width=Math.max(2,Math.min(100,pct))+"%"; el.style.background=color; }
function battColor(p){ return p<15? "var(--bad)" : p<30? "var(--warn)" : "var(--ok)"; }
function fmtSize(n){
  if(n<1024) return n+" B";
  if(n<1048576) return (n/1024).toFixed(1)+" KB";
  if(n<1073741824) return (n/1048576).toFixed(1)+" MB";
  return (n/1073741824).toFixed(2)+" GB";
}
function fmtDate(ts){ return new Date(ts*1000).toLocaleString(); }

function render(d){
  lastData = d;
  byId("hostline").textContent = d.hostname + " · " + d.kernel + " · " + d.machine;
  byId("upd").textContent = "Updated " + fmtClock(d.time);
  byId("upd").title = fmtDate(d.time) + " · auto-refresh every " + Math.round(REFRESH_MS/1000) + " s";
  const b = d.battery || {};
  if(b.error){
    byId("battpct").textContent="--"; byId("battstatus").textContent="error: "+b.error; byId("bolt").textContent="";
    byId("battvolt").textContent="--"; byId("battcurr").textContent="--"; byId("batthealth").textContent="--"; byId("battusb").textContent="--";
    setBar(byId("battlvl"),0,"var(--bad)");
  } else {
    const pct = b.capacity ?? 0;
    byId("battpct").textContent=pct;
    setBar(byId("battlvl"), pct, battColor(pct));
    const S={charging:"CHARGING",discharging:"DISCHARGING",full:"FULL",not_charging:"NOT CHARGING",absent:"NO BATTERY"};
    byId("battstatus").textContent = S[b.status] || b.status || "--";
    byId("bolt").textContent = b.charging ? "⚡" : "";
    byId("battvolt").textContent = (b.voltage_mv/1000).toFixed(2)+" V";
    let cur="0 mA";
    if(b.charging && b.charge_current_ma>0) cur="+"+b.charge_current_ma.toFixed(0)+" mA";
    else if(b.discharge_current_ma>0) cur="-"+b.discharge_current_ma.toFixed(0)+" mA";
    byId("battcurr").textContent=cur;
    byId("batthealth").textContent = b.health==="good" ? "good" : "BAD";
    byId("battusb").textContent = b.vbus ? "plugged in" : "no";
  }
  const c = d.cpu;
  byId("cpupct").textContent = c.percent.toFixed(1)+"%";
  setBar(byId("cpubar"), c.percent, colorFor(c.percent,true));
  byId("cpumodel").textContent = c.model || "--";
  byId("loadavg").textContent = d.load.map(x=>x.toFixed(2)).join("  ");
  byId("cputemp").textContent = c.temp_c!=null ? ("Temp "+c.temp_c.toFixed(1)+" °C") : "Temp —";
  byId("cputemp").style.color = c.temp_c>=70 ? "var(--bad)" : c.temp_c>=60 ? "var(--warn)" : "";
  byId("cputemp").title = c.temp_c>=60 ? "High temperature" : "";
  byId("cpufreq").textContent = c.freq_mhz ? (c.freq_mhz+" MHz") : "—";
  byId("cpuinfo2").textContent = (c.cores||1)+" core"+(c.cores>1?"s":"");
  const m = d.memory;
  byId("mempct").textContent = m.used_pct.toFixed(0)+"%";
  byId("memused").textContent = fmtMB(m.used_mb)+" / "+fmtMB(m.total_mb);
  setBar(byId("membar"), m.used_pct, colorFor(m.used_pct,true));
  byId("memavail").textContent = fmtMB(m.available_mb);
  byId("memfree").textContent = fmtMB(m.free_mb);
  byId("memcache").textContent = fmtMB(m.cache_mb);
  const sw = d.swap;
  byId("swappct").textContent = sw.total_mb>0 ? sw.used_pct.toFixed(0)+"%" : "—";
  byId("swapused").textContent = sw.total_mb>0 ? (fmtMB(sw.used_mb)+" / "+fmtMB(sw.total_mb)) : "no swap";
  setBar(byId("swapbar"), sw.total_mb>0?sw.used_pct:0, colorFor(sw.used_pct,true));
  byId("swapdev").textContent = sw.devices.length ? sw.devices.map(x=>x.file+" ("+x.size_mb+" MB)").join(", ") : "no active swap";
  const dk = d.disk;
  byId("diskpct").textContent = dk.used_pct.toFixed(0)+"%";
  byId("diskused").textContent = dk.used_gb.toFixed(2)+" GB used";
  setBar(byId("diskbar"), dk.used_pct, colorFor(dk.used_pct,true));
  byId("disktotal").textContent = dk.total_gb.toFixed(1)+" GB";
  byId("diskfree").textContent = dk.free_gb.toFixed(1)+" GB";
  byId("uptime").textContent = d.uptime;
  byId("kernel").textContent = d.kernel;
  byId("sysmodel").textContent = d.model || "—";
  byId("syshost").textContent = d.hostname || "—";
  const n = d.network || {};
  byId("netif").textContent = n.iface || "—";
  byId("netip").textContent = n.ip || "—";
  byId("netssid").textContent = n.ssid || "—";
  if(n.freq_mhz){
    const f = Number(n.freq_mhz);
    let ch = null;
    if(f >= 2412 && f <= 2484) ch = (f===2484 ? 14 : (f-2407)/5);
    else if(f >= 5000) ch = (f-5000)/5;
    byId("netfreq").textContent = (ch!=null ? "Ch "+ch+" · " : "") + Math.round(f) + " MHz";
  } else byId("netfreq").textContent = "—";
  if(n.signal_dbm!=null){
    const q = n.quality!=null ? " ("+Math.round(n.quality)+"%)" : "";
    byId("signal").textContent = n.signal_dbm+" dBm"+q;
  } else byId("signal").textContent="—";
  byId("rxrate").textContent = n.rx_bitrate || "—";
  byId("txrate").textContent = n.tx_bitrate || "—";
  byId("nowtime").textContent = fmtDate(d.time);
  const svcList = d.services || [];
  const svcOnline = svcList.filter(s=>s.online).length;
  byId("sysservices").textContent = svcOnline + " of " + svcList.length + " online";
  byId("sysprocs").textContent = (d.process_count||0) + " total · " + (d.running||0) + " running now";
  renderSpeed(d.speedtest || null);
  const svcHost = location.hostname || "127.0.0.1";
  renderServices(d.services || [], svcHost);
  updateProcesses(d);
}

function servicePill(s){
  if(s.id==="adguard"){
    if(s.online) return {text:"online :53/:3000", cls:"ok"};
    if(s.partial) return {text:"degraded", cls:"warn"};
    return {text:"stopped", cls:"off"};
  }
  const label = s.proto==="dns" ? "online :53" :
                s.proto==="vpn" ? "online" :
                ("online :"+s.port);
  return s.online ? {text:label, cls:"ok"} : {text:"stopped", cls:"off"};
}

function renderServices(list, svcHost){
  const box = byId("services");
  const ids = new Set();
  for(const s of list){
    ids.add(s.id);
    let row = svcEls.get(s.id);
    if(!row){
      row = document.createElement("div"); row.className="svc";
      const dot = document.createElement("span"); dot.className="dot";
      const info = document.createElement("div"); info.style.minWidth="0"; info.style.flex="1";
      const line = document.createElement("div");
      const name = document.createElement("a"); name.className="name";
      const pill = document.createElement("span"); pill.className="pill"; pill.style.marginLeft="8px";
      line.appendChild(name); line.appendChild(pill);
      const desc = document.createElement("div"); desc.className="desc";
      const hint = document.createElement("div"); hint.className="hint"; hint.style.display="none";
      const actions = document.createElement("div"); actions.className="svc-actions";
      info.appendChild(line); info.appendChild(desc); info.appendChild(hint); info.appendChild(actions);
      row.appendChild(dot); row.appendChild(info);
      row._refs = {dot, name, pill, desc, hint, actions, actionsSig:"", buttons:[]};
      svcEls.set(s.id, row);
      box.appendChild(row);
    }
    const r = row._refs;
    let url = null;
    if(s.online){
      if(s.kind==="http") url="http://"+svcHost+":"+s.port;
      else if(s.kind==="vnc") url="vnc://"+svcHost+":"+s.port;
      else if(s.kind==="ssh") url="ssh://root@"+svcHost;
    }
    r.name.textContent = s.name;
    if(url){
      r.name.href = url; r.name.target = "_blank"; r.name.rel = "noopener"; r.name.classList.remove("plain");
    } else {
      r.name.removeAttribute("href"); r.name.removeAttribute("target"); r.name.removeAttribute("rel"); r.name.classList.add("plain");
    }
    r.dot.className = "dot" + (s.online ? " ok" : "");
    const pv = servicePill(s);
    r.pill.textContent = pv.text;
    r.pill.className = "pill " + pv.cls;
    r.desc.textContent = s.desc || "";
    if(!s.online && s.hint){
      r.hint.textContent = s.hint; r.hint.style.display = "";
    } else {
      r.hint.style.display = "none"; r.hint.textContent = "";
    }
    const all = (s.control && s.actions) ? s.actions.slice() : [];
    const acts = s.online ? all.filter(a=>a!=="start") : all.filter(a=>a==="start");
    const sig = (s.control||"") + "|" + acts.join(",");
    if(sig !== r.actionsSig){
      r.actionsSig = sig;
      r.actions.innerHTML = "";
      r.buttons = [];
      const labels={start:"Start", stop:"Stop", restart:"Restart"};
      for(const act of acts){
        const b=document.createElement("button");
        b.type="button";
        b.className="btn small"+(act==="stop"?" danger":act==="restart"?" warn":"");
        b.textContent=labels[act]||act;
        b.dataset.act=act;
        b.onclick=()=>svcAction(s.control, act, s.name);
        r.actions.appendChild(b); r.buttons.push(b);
      }
    }
    const busy = svcBusy.has(s.control);
    row.classList.toggle("busy", busy);
    for(const b of r.buttons) b.disabled = busy;
  }
  for(const [id,row] of Array.from(svcEls.entries())){
    if(!ids.has(id)){ row.remove(); svcEls.delete(id); }
  }
  // keep fixed service order without moving nodes every tick
  const desired = list.map(s=>svcEls.get(s.id)).filter(Boolean);
  if(desired.some((el,i)=>box.children[i] !== el)){
    for(const el of desired) box.appendChild(el);
  }
}

function procSort(a,b){
  let av,bv;
  switch(sortKey){
    case "pid": av=a.pid; bv=b.pid; break;
    case "user": av=a.user; bv=b.user; break;
    case "nice": av=a.nice; bv=b.nice; break;
    case "virt": av=a.virt_mb; bv=b.virt_mb; break;
    case "rss": av=a.rss_mb; bv=b.rss_mb; break;
    case "state": av=a.state; bv=b.state; break;
    case "cpu": av=a.cpu; bv=b.cpu; break;
    case "mem": av=a.mem_pct; bv=b.mem_pct; break;
    case "time": av=a.time_ticks; bv=b.time_ticks; break;
    case "cmd": av=a.cmd.toLowerCase(); bv=b.cmd.toLowerCase(); break;
    default: av=a.cpu; bv=b.cpu;
  }
  if(av<bv) return -1*sortDir;
  if(av>bv) return 1*sortDir;
  return a.pid-b.pid;
}

const STATE_NAMES={R:"running",S:"sleeping",D:"disk wait",Z:"zombie",T:"stopped",t:"tracing stop",I:"idle",X:"dead"};

function makeProcRow(p){
  const tr=document.createElement("tr");
  tr.dataset.pid=p.pid;
  const c={};
  function addTd(key, cls, label){
    const td=document.createElement("td"); if(cls) td.className=cls; td.dataset.label=label; tr.appendChild(td); c[key]=td; return td;
  }
  addTd("pid","num","PID");
  addTd("user","num","USER");
  addTd("nice","num","NI");
  addTd("virt","num","VIRT");
  addTd("rss","num","RES");
  addTd("state","num","STATE");
  c.cpuTd=addTd("cpu","num","CPU%");
  c.memTd=addTd("mem","num","MEM%");
  addTd("time","num","TIME+");
  addTd("cmd","cmd","COMMAND");
  c.act=addTd("act","num act","ACTIONS");
  c.cpuBox=document.createElement("div"); c.cpuBox.className="meter";
  c.cpuFill=document.createElement("i"); c.cpuFill.className="mfill";
  c.cpuTxt=document.createElement("span"); c.cpuTxt.className="mtxt";
  c.cpuBox.appendChild(c.cpuFill); c.cpuBox.appendChild(c.cpuTxt); c.cpuTd.appendChild(c.cpuBox);
  c.memBox=document.createElement("div"); c.memBox.className="meter";
  c.memFill=document.createElement("i"); c.memFill.className="mfill";
  c.memTxt=document.createElement("span"); c.memTxt.className="mtxt";
  c.memBox.appendChild(c.memFill); c.memBox.appendChild(c.memTxt); c.memTd.appendChild(c.memBox);
  if(p.protected){
    const sp=document.createElement("span"); sp.className="muted small"; sp.textContent="protected"; c.act.appendChild(sp);
  } else {
    const b=document.createElement("button"); b.type="button"; b.className="btn small iconbtn";
    b.textContent="⋯"; b.title="Process actions"; b.setAttribute("aria-label","Actions for PID "+p.pid);
    b.dataset.procmenu="1"; c.act.appendChild(b);
  }
  tr._cells=c;
  return tr;
}

function fillProcRow(tr, p){
  tr.dataset.cmd = p.cmd;
  const c = tr._cells;
  c.pid.textContent = p.pid;
  c.user.textContent = p.user;
  c.nice.textContent = p.nice;
  c.virt.textContent = fmtMB(p.virt_mb);
  c.rss.textContent = fmtMB(p.rss_mb);
  c.state.textContent = p.state;
  c.state.className = "num st-"+p.state;
  c.state.title = STATE_NAMES[p.state] || p.state;
  c.time.textContent = p.time;
  c.cmd.textContent = p.cmd;
  c.cmd.title = p.cmd;
  c.cpuFill.style.width = Math.max(0, Math.min(100, p.cpu))+"%";
  c.cpuFill.style.background = p.cpu >= 50 ? "rgba(229,72,77,.55)" : p.cpu >= 20 ? "rgba(241,165,58,.55)" : "rgba(76,201,240,.4)";
  c.cpuTxt.textContent = p.cpu.toFixed(1)+"%";
  c.memFill.style.width = Math.max(0, Math.min(100, p.mem_pct))+"%";
  c.memFill.style.background = "rgba(57,193,119,.45)";
  c.memTxt.textContent = p.mem_pct.toFixed(1)+"%";
}

function updateProcesses(d){
  const procs = d.processes || [];
  const q = (byId("filter").value || "").trim().toLowerCase();
  const present = new Set();
  for(const p of procs) present.add(p.pid);
  for(const [pid,tr] of Array.from(procRows.entries())){
    if(!present.has(pid)){ tr.remove(); procRows.delete(pid); }
  }
  const selected = procs.filter(p => !q || String(p.pid)===q || p.cmd.toLowerCase().includes(q) || p.user.toLowerCase().includes(q));
  const desiredMap = new Map(selected.map(p=>[p.pid,p]));
  const desiredIds = new Set(desiredMap.keys());
  const tbody = byId("proctbody");
  const frozen = procHover || procFocus || !!openMenuEl || byId("modalBack").classList.contains("show");
  function rowFor(p){
    let tr = procRows.get(p.pid);
    if(!tr){ tr = makeProcRow(p); procRows.set(p.pid, tr); }
    fillProcRow(tr, p);
    return tr;
  }
  if(frozen){
    for(const tr of Array.from(tbody.children)){
      const pid = Number(tr.dataset.pid);
      const p = desiredMap.get(pid);
      if(!p){ tr.remove(); continue; }
      fillProcRow(tr, p);
    }
    const inDom = new Set(Array.from(tbody.children).map(tr=>Number(tr.dataset.pid)));
    for(const p of selected){
      if(!inDom.has(p.pid)) tbody.appendChild(rowFor(p));
    }
  } else {
    selected.sort(procSort);
    for(const tr of Array.from(tbody.children)){
      if(!desiredIds.has(Number(tr.dataset.pid))) tr.remove();
    }
    for(const p of selected) tbody.appendChild(rowFor(p));
  }
  document.querySelectorAll("th[data-sort]").forEach(th=>{
    if(th.dataset.sort === sortKey) th.setAttribute("aria-sort", sortDir<0 ? "descending" : "ascending");
    else th.removeAttribute("aria-sort");
  });
  byId("procsummary").textContent = "· "+selected.length+" of "+procs.length+" processes · "+(d.running||0)+" running now · sorted by "+sortKey+(sortDir<0?" ↓":" ↑");
}

(function(){
  const tbody=byId("proctbody");
  tbody.addEventListener("pointerenter", e=>{ if(e.pointerType==="mouse") procHover=true; });
  tbody.addEventListener("pointerleave", e=>{ if(e.pointerType==="mouse") procHover=false; });
  tbody.addEventListener("focusin", ()=>{ procFocus=true; });
  tbody.addEventListener("focusout", e=>{ if(!tbody.contains(e.relatedTarget)) procFocus=false; });
})();

byId("proctbody").addEventListener("click", ev => {
  const btn = ev.target.closest("button[data-procmenu]");
  if(!btn) return;
  const tr = btn.closest("tr");
  const pid = Number(tr.dataset.pid), cmd = tr.dataset.cmd || "";
  showMenu(btn, [
    {label:"Terminate (SIGTERM)", onClick:()=>killPid(pid, 15, cmd)},
    {sep:true},
    {label:"Force kill (SIGKILL)", danger:true, onClick:()=>killPid(pid, 9, cmd)}
  ]);
});

function applySort(k){
  if(sortKey === k) sortDir = -sortDir; else { sortKey = k; sortDir = -1; }
  if(lastData) updateProcesses(lastData);
}
document.querySelectorAll("th[data-sort]").forEach(th => {
  th.addEventListener("click", ()=>applySort(th.dataset.sort));
  th.addEventListener("keydown", e=>{
    if(e.key==="Enter" || e.key===" "){ e.preventDefault(); applySort(th.dataset.sort); }
  });
});

async function killPid(pid, sig, cmd){
  const isKill = sig===9;
  const label = isKill ? "SIGKILL (force)" : "SIGTERM (terminate)";
  const ok = await uiConfirm(
    "<b>"+label+"</b> to PID <b>"+pid+"</b><br><span style='font-family:ui-monospace,monospace;font-size:11.5px'>"+escHtml(cmd)+"</span>"+
    (isKill ? "<br><br>This signal cannot be caught or ignored and may lose unsaved data.<br><br>Type <b>KILL</b> below to confirm." : ""),
    {title: isKill ? "Force kill process" : "Terminate process", danger:true,
     okLabel: isKill ? "Send SIGKILL" : "Send SIGTERM",
     requireText: isKill ? "KILL" : null,
     placeholder: isKill ? "Type KILL to confirm" : ""}
  );
  if(!ok) return;
  try{
    const r=await apiPost("/api/kill",{pid:pid,signal:sig});
    const j=await r.json().catch(()=>({}));
    if(r.ok && j.ok){ toast("Signal "+sig+" sent to PID "+pid, true); refresh(); }
    else toast("Error: "+(j.error||("HTTP "+r.status)), false);
  }catch(e){ toast("Error: "+e, false); }
}

// ---------- Shell ----------
let shellSid=null, shellOff=0, shellTimer=null, shellHist=[], shellHIdx=-1, shellOpening=false;
function stripAnsi(s){
  return s.replace(/\x1b\[[0-9;?]*[A-Za-z]/g,"").replace(/\r\n/g,"\n").replace(/\r/g,"\n");
}
function appendShell(text){
  const out=byId("shellout");
  out.textContent += stripAnsi(text);
  if(out.textContent.length > 150000) out.textContent = out.textContent.slice(-120000);
  out.scrollTop = out.scrollHeight;
}
function syncShellButtons(){
  const connected = !!shellSid;
  const btnC = byId("btnShellConnect");
  btnC.disabled = connected || shellOpening;
  btnC.textContent = shellOpening ? "Connecting…" : (connected ? "Connected" : "Connect");
  byId("btnShellClose").disabled = !connected;
  byId("btnShellCtrlC").disabled = !connected;
}
function shellSetStatus(msg){ byId("shellstatus").textContent = msg; }
async function shellOpen(){
  if(shellSid){ byId("shellinput").focus(); return true; }
  if(shellOpening) return false;
  shellOpening=true; syncShellButtons(); shellSetStatus("connecting...");
  try{
    const r=await apiPost("/api/shell/open");
    const j=await r.json();
    if(!r.ok) throw new Error(j.error||("HTTP "+r.status));
    shellSid=j.id; shellOff=0; shellOpening=false;
    byId("shellout").textContent="";
    shellSetStatus("connected · session "+shellSid.slice(0,6));
    syncShellButtons();
    byId("shellinput").focus();
    shellPoll();
    return true;
  }catch(e){ shellOpening=false; shellSetStatus("error: "+e.message); syncShellButtons(); return false; }
}
async function shellPoll(){
  if(!shellSid) return;
  try{
    const r=await fetch("/api/shell/output?id="+encodeURIComponent(shellSid)+"&offset="+shellOff,{cache:"no-store"});
    if(r.status===404){ shellSid=null; shellSetStatus("session closed"); syncShellButtons(); return; }
    const j=await r.json();
    if(j.data) appendShell(j.data);
    if(typeof j.offset==="number") shellOff=j.offset;
    if(j.alive===false){
      shellSetStatus("session closed");
      shellSid=null; syncShellButtons(); return;
    }
  }catch(e){}
  const active = !document.hidden && byId("tab-shell").classList.contains("active");
  shellTimer=setTimeout(shellPoll, active ? 350 : 1500);
}
async function shellWrite(text){
  if(!shellSid) return false;
  try{
    const r=await apiPost("/api/shell/input",{id:shellSid,data:text});
    return r.ok;
  }catch(e){ return false; }
}
async function shellClose(){
  const sid=shellSid;
  if(!sid){ shellSetStatus("not connected"); syncShellButtons(); return; }
  const ok=await uiConfirm("Close the active shell session? Running commands in that session will be interrupted.",
    {title:"Close shell session", danger:true, okLabel:"Close session"});
  if(!ok) return;
  shellSid=null; shellOff=0;
  clearTimeout(shellTimer);
  if(sid){ try{ await apiPost("/api/shell/close",{id:sid}); }catch(e){} }
  shellSetStatus("closed"); syncShellButtons();
}
byId("btnShellConnect").onclick=()=>{ shellOpen(); };
byId("btnShellClose").onclick=shellClose;
byId("btnShellClear").onclick=()=>{ byId("shellout").textContent=""; };
byId("btnShellCtrlC").onclick=async()=>{
  if(!shellSid){ toast("Shell not connected", false); return; }
  await shellWrite("\u0003"); byId("shellinput").focus();
};
byId("shellform").addEventListener("submit", async e=>{
  e.preventDefault();
  const inp=byId("shellinput"); const cmd=inp.value; inp.value="";
  if(!shellSid){
    const ok=await shellOpen();
    if(!ok){ toast("Could not open shell", false); return; }
  }
  if(cmd.trim()){ shellHist.push(cmd); shellHIdx=shellHist.length; }
  await shellWrite(cmd+"\n");
  byId("shellinput").focus();
});
byId("shellinput").addEventListener("keydown", e=>{
  if(e.key==="ArrowUp"){ if(shellHIdx>0){ shellHIdx--; byId("shellinput").value=shellHist[shellHIdx]||""; } e.preventDefault(); }
  else if(e.key==="ArrowDown"){ if(shellHIdx<shellHist.length-1){ shellHIdx++; byId("shellinput").value=shellHist[shellHIdx]||""; } else { shellHIdx=shellHist.length; byId("shellinput").value=""; } e.preventDefault(); }
});

// ---------- Files ----------
let curPath="/", curParent=null, filesReq=0;
const FILE_ICONS={
  dir:'<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M1.5 3.5A1.5 1.5 0 0 1 3 2h3.2c.4 0 .8.2 1.1.5l.9.9H13a1.5 1.5 0 0 1 1.5 1.5v7.6A1.5 1.5 0 0 1 13 14H3a1.5 1.5 0 0 1-1.5-1.5z" fill="currentColor"/></svg>',
  file:'<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M3 2h6l4 4v8a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z" fill="currentColor" opacity=".85"/><path d="M9 2v4h4" fill="none" stroke="#0c1117" stroke-width="1.2"/></svg>',
  link:'<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M6.4 9.6l3.2-3.2"/><path d="M7 4.6l1.1-1.1a2.6 2.6 0 0 1 3.7 3.7L10.7 8.3"/><path d="M9 11.4l-1.1 1.1a2.6 2.6 0 0 1-3.7-3.7L5.3 7.7"/></svg>'
};
function fileIcon(type, color){
  const sp=document.createElement("span"); sp.className="icon"; sp.style.color=color||"#8ba0b6";
  sp.innerHTML = FILE_ICONS[type] || FILE_ICONS.file; return sp;
}
function filesStatus(msg){ byId("filesstatus").textContent=msg||""; }
function renderCrumb(path){
  const nav=byId("filescrumb"); nav.innerHTML="";
  const parts=String(path||"/").split("/").filter(Boolean);
  if(!parts.length){ const cur=document.createElement("span"); cur.className="cur"; cur.textContent="/"; nav.appendChild(cur); return; }
  const root=document.createElement("button"); root.type="button"; root.textContent="/"; root.onclick=()=>filesLoad("/"); nav.appendChild(root);
  let acc="";
  parts.forEach((part,i)=>{
    if(i>0){ const sep=document.createElement("span"); sep.className="sep"; sep.textContent="/"; nav.appendChild(sep); }
    acc += "/"+part;
    if(i===parts.length-1){ const cur=document.createElement("span"); cur.className="cur"; cur.textContent=part; nav.appendChild(cur); }
    else { const b=document.createElement("button"); b.type="button"; b.textContent=part; b.onclick=()=>filesLoad(acc); nav.appendChild(b); }
  });
}
async function filesLoad(path){
  const req=++filesReq;
  filesStatus("loading...");
  try{
    const r=await fetch("/api/files?path="+encodeURIComponent(path),{cache:"no-store"});
    const j=await r.json();
    if(!r.ok) throw new Error(j.error||("HTTP "+r.status));
    if(req!==filesReq) return;
    curPath=j.path; curParent=j.parent;
    byId("filespath").value=curPath;
    byId("filesinfo").textContent = " · "+j.entries.length+" items";
    filesStatus("");
    renderCrumb(curPath);
    renderFiles(j);
  }catch(e){ if(req===filesReq) filesStatus("Error: "+e.message); }
}
function makeCell(label, cls){
  const td=document.createElement("td"); if(cls) td.className=cls; td.dataset.label=label; return td;
}
function renderFiles(d){
  const tb=byId("filestbody"); tb.innerHTML="";
  if(d.parent){
    const tr=document.createElement("tr");
    const td=document.createElement("td"); td.className="name"; td.dataset.label="Name"; td.style.gridColumn="1/-1";
    const a=document.createElement("a"); a.textContent=".."; a.href="#";
    a.onclick=(e)=>{e.preventDefault(); filesLoad(d.parent);};
    td.appendChild(a); tr.appendChild(td);
    tb.appendChild(tr);
  }
  for(const e of d.entries){
    const tr=document.createElement("tr"); if(e.type==="dir") tr.className="dir";
    const tdName=makeCell("Name","name");
    tdName.appendChild(fileIcon(e.type, e.type==="dir" ? "#7fd1ae" : e.type==="link" ? "#4cc9f0" : "#8ba0b6"));
    const a=document.createElement("a"); a.href="#";
    a.textContent=e.name + (e.link ? " → "+e.link : "");
    if(e.type==="dir"){
      a.onclick=(ev)=>{ev.preventDefault(); filesLoad(e.path);};
    } else {
      a.href="/api/files/download?path="+encodeURIComponent(e.path);
    }
    tdName.appendChild(a);
    tr.appendChild(tdName);
    const tdSize=makeCell("Size","num"); tdSize.textContent=e.type==="dir" ? "—" : fmtSize(e.size); tr.appendChild(tdSize);
    const tdDate=makeCell("Modified","num");
    tdDate.textContent = (e.mtime && e.mtime > 315532800) ? fmtDate(e.mtime) : "—";
    if(e.mtime) tdDate.title = new Date(e.mtime*1000).toLocaleString();
    tr.appendChild(tdDate);
    const tdMode=makeCell("Permissions"); tdMode.textContent=e.mode; tr.appendChild(tdMode);
    const tdAct=makeCell("Actions","act");
    if(e.deletable === false){
      const sp=document.createElement("span"); sp.className="muted small"; sp.textContent="protected";
      sp.title="Protected system path"; tdAct.appendChild(sp);
    } else {
      const btn=document.createElement("button"); btn.type="button"; btn.className="btn small iconbtn";
      btn.textContent="⋯"; btn.title="File actions"; btn.setAttribute("aria-label","Actions for "+e.name);
      btn.onclick=()=>{
        const items=[];
        if(e.type!=="dir"){
          items.push({label:"Download", href:"/api/files/download?path="+encodeURIComponent(e.path), download:true});
          items.push({sep:true});
        }
        items.push({label:"Delete", danger:true, onClick:()=>deleteEntry(e)});
        showMenu(btn, items);
      };
      tdAct.appendChild(btn);
    }
    tr.appendChild(tdAct);
    tb.appendChild(tr);
  }
}
async function deleteEntry(e){
  const needType = e.type==="dir";
  const html = "Delete <b>"+escHtml(e.name)+"</b>?"+
    (needType ? "<br>This permanently deletes the folder and everything inside it." : "")+
    "<br><span style='font-family:ui-monospace,monospace;font-size:11.5px'>"+escHtml(e.path)+"</span>"+
    (needType ? "<br><br>Type <b>"+escHtml(e.name)+"</b> below to confirm." : "");
  const ok = await uiConfirm(html, {title: needType ? "Delete folder" : "Delete file", danger:true, okLabel:"Delete",
    requireText: needType ? e.name : null, placeholder: needType ? ("Type "+e.name) : ""});
  if(!ok) return;
  try{
    const r=await apiPost("/api/files/delete",{path:e.path,confirm:true,typed:e.name});
    const j=await r.json().catch(()=>({}));
    if(!r.ok || !j.ok) throw new Error(j.error||("HTTP "+r.status));
    toast("Deleted: "+e.name, true); filesLoad(curPath);
  }catch(err){ toast("Delete error: "+err.message, false); }
}
async function uploadFiles(fileList){
  const files=Array.from(fileList||[]);
  if(!files.length) return;
  let okCount=0, failCount=0;
  for(let i=0;i<files.length;i++){
    const f=files[i];
    filesStatus("uploading "+f.name+" ("+(i+1)+"/"+files.length+")...");
    try{
      const r=await fetch("/api/files/upload?path="+encodeURIComponent(curPath)+"&name="+encodeURIComponent(f.name),
        {method:"POST",headers:postHeaders(false),body:f});
      const j=await r.json().catch(()=>({}));
      if(!r.ok||!j.ok) throw new Error(j.error||("HTTP "+r.status));
      okCount++;
    }catch(e){ failCount++; toast("Upload failed for "+f.name+": "+e.message, false); }
  }
  byId("filesup").value="";
  let summary;
  if(failCount===0){
    summary = "Uploaded "+okCount+" file"+(okCount===1?"":"s");
    toast("Upload complete ("+okCount+" file"+(okCount===1?"":"s")+")", true);
  } else {
    summary = "Uploaded "+okCount+" of "+files.length+" · "+failCount+" failed";
    toast("Upload finished: "+okCount+" ok, "+failCount+" failed", false);
  }
  await filesLoad(curPath);
  filesStatus(summary);
}
byId("btnFilesUp").onclick=()=>{ if(curParent) filesLoad(curParent); };
byId("btnFilesGo").onclick=()=>{ filesLoad(byId("filespath").value || "/"); };
byId("filespath").addEventListener("keydown",e=>{ if(e.key==="Enter"){ e.preventDefault(); filesLoad(byId("filespath").value||"/"); }});
byId("btnFilesRefresh").onclick=()=>filesLoad(curPath);
byId("btnFilesMkdir").onclick=async()=>{
  const name=await uiPrompt("New folder","Enter a name for the new folder in <b>"+escHtml(curPath)+"</b>.","Folder name","Create folder");
  if(!name) return;
  try{
    const r=await apiPost("/api/files/mkdir",{path:curPath,name:name});
    const j=await r.json().catch(()=>({}));
    if(!r.ok||!j.ok) throw new Error(j.error||("HTTP "+r.status));
    toast("Folder created: "+name, true); filesLoad(curPath);
  }catch(e){ toast("Error: "+e.message, false); }
};
byId("btnFilesUpload").onclick=()=>byId("filesup").click();
byId("filesup").addEventListener("change", ()=>{ uploadFiles(byId("filesup").files); });
(function(){
  const card=byId("filescard");
  card.addEventListener("dragover", e=>{
    if(e.dataTransfer && Array.from(e.dataTransfer.types||[]).includes("Files")){
      e.preventDefault(); card.classList.add("dragover");
    }
  });
  card.addEventListener("dragleave", e=>{ if(!card.contains(e.relatedTarget)) card.classList.remove("dragover"); });
  card.addEventListener("drop", e=>{
    e.preventDefault(); card.classList.remove("dragover");
    if(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
  });
})();

// ---------- History ----------
let histData=null, histLoaded=false, histLoadingFlag=false, histInstances=[];
const HIST_CHARTS=[
  {key:"cpu", title:"CPU", unit:"%", color:"#4cc9f0", max:100, threshold:90, fmt:v=>v==null?"—":v.toFixed(1)+"%" },
  {key:"mem", title:"Memory (RAM)", unit:"%", color:"#39c177", max:100, threshold:85, fmt:v=>v==null?"—":v.toFixed(1)+"%", extra:(i,s)=>s.mem_avail_mb[i]!=null?"available "+s.mem_avail_mb[i].toFixed(1)+" MB":null },
  {key:"swap", title:"Swap", unit:"%", color:"#f1a53a", max:null, threshold:50, fmt:v=>v==null?"—":v.toFixed(1)+"%", extra:(i,s)=>s.swap_used_mb[i]!=null?s.swap_used_mb[i].toFixed(1)+" MB in use":null },
  {key:"disk", title:"Disk (SD)", unit:"%", color:"#f06a6a", max:100, threshold:85, fmt:v=>v==null?"—":v.toFixed(1)+"%", extra:(i,s)=>s.disk_free_gb[i]!=null?"free "+s.disk_free_gb[i].toFixed(2)+" GB":null, empty:"no disk data in range" },
  {key:"temp", title:"Temperature (CPU)", unit:"°C", color:"#ff8a65", max:100, threshold:70, fmt:v=>v==null?"—":v.toFixed(1)+" °C", empty:"no temperature data in range" },
  {key:"load", title:"Load (1 min avg)", unit:"", color:"#c06cf0", max:null, threshold:2, fmt:v=>v==null?"—":v.toFixed(2) }
];
const HIST_COLORS={reboot:"#4cc9f0",memoria:"#f1a53a",swap:"#f1a53a",disco:"#e5484d",cpu:"#e5484d",carga:"#c06cf0",temperatura:"#ff8a65"};
function pad2(n){ return String(n).padStart(2,"0"); }
function tsToLocalInput(t,up){ const m=(up?Math.ceil(t/60):Math.floor(t/60))*60; const d=new Date(m*1000); return d.getFullYear()+"-"+pad2(d.getMonth()+1)+"-"+pad2(d.getDate())+"T"+pad2(d.getHours())+":"+pad2(d.getMinutes()); }
function histEsc(v){ return String(v==null?"":v).replace(/[&<>"]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c])); }
function hexToRgba(hex,a){ const h=hex.replace("#",""); const n=parseInt(h,16); return "rgba("+((n>>16)&255)+","+((n>>8)&255)+","+(n&255)+","+a+")"; }
function showHistTip(html,x,y){ const t=byId("histTip"); t.innerHTML=html; t.style.display="block"; const w=t.offsetWidth||220, h=t.offsetHeight||80; t.style.left=Math.max(6,Math.min(window.innerWidth-w-6,x+14))+"px"; t.style.top=Math.max(6,Math.min(window.innerHeight-h-6,y+14))+"px"; }
function hideHistTip(){ const t=byId("histTip"); if(t) t.style.display="none"; }
function fmtAxisTime(t,span){ const d=new Date(t*1000); if(span<=2*86400) return pad2(d.getHours())+":"+pad2(d.getMinutes()); return pad2(d.getDate())+"/"+pad2(d.getMonth()+1)+" "+pad2(d.getHours())+":"+pad2(d.getMinutes()); }
function histFullRange(){
  const t=(histData&&histData.series&&histData.series.t)||[];
  return t.length ? [t[0], t[t.length-1]] : [null, null];
}
function updateHistLimits(){
  if(!histData||!histData.series.t.length) return;
  const r=histFullRange(); if(r[0]==null) return;
  const a=tsToLocalInput(r[0],false), b=tsToLocalInput(r[1],true);
  for(const id of ["histFrom","histTo"]){
    const el=byId(id); el.min=a; el.max=b;
    if(!el.value) el.value=(id==="histFrom"?a:b);
  }
}
function histFilterRange(){
  const s=histData.series; if(!s.t.length) return {from:0,to:0,idx:[]};
  const parse=v=>{ if(!v) return null; const d=new Date(v); return isNaN(d.getTime())?null:d.getTime()/1000; };
  let from=parse(byId("histFrom").value), to=parse(byId("histTo").value);
  if(from==null) from=s.t[0]; if(to==null) to=s.t[s.t.length-1];
  if(from>to){
    const x=from; from=to; to=x;
    const a=byId("histFrom").value; byId("histFrom").value=byId("histTo").value; byId("histTo").value=a;
    toast("From/To were reversed — range swapped", true);
  }
  const idx=[]; for(let i=0;i<s.t.length;i++) if(s.t[i]>=from && s.t[i]<=to) idx.push(i);
  return {from,to,idx};
}
async function loadHistory(force){
  if(histLoadingFlag) return;
  if(histLoaded && !force) return;
  histLoadingFlag=true; hideHistTip();
  byId("histLoading").style.display="flex";
  byId("histContent").style.display="none";
  byId("histEmpty").style.display="none";
  byId("histstatus").textContent="loading...";
  const t0=Date.now();
  try{
    const r=await fetch("/api/history",{cache:"no-store"});
    const j=await r.json();
    if(!r.ok||!j.ok) throw new Error(j.error||("HTTP "+r.status));
    histData=j; histLoaded=true;
    const wait=Math.max(0,850-(Date.now()-t0));
    if(wait) await new Promise(res=>setTimeout(res,wait));
    updateHistLimits();
    byId("histstatus").textContent="";
    renderHistory();
  }catch(e){
    byId("histEmpty").style.display="block";
    byId("histEmpty").textContent="Error loading history: "+e.message;
    byId("histstatus").textContent="error";
    toast("History error: "+e.message,false);
  }finally{
    histLoadingFlag=false;
    byId("histLoading").style.display="none";
  }
}
function renderHistory(){
  if(!histData) return;
  const s=histData.series, rng=histFilterRange();
  if(!s.t.length){
    byId("histContent").style.display="none";
    byId("histEmpty").style.display="block";
    byId("histEmpty").textContent="No samples in history yet.";
    byId("histmeta").textContent="0 samples";
    return;
  }
  if(!rng.idx.length){
    byId("histContent").style.display="none";
    byId("histEmpty").style.display="block";
    byId("histEmpty").textContent="No samples in the selected range.";
    byId("histmeta").textContent="0 samples";
    return;
  }
  const events=(histData.events||[]).filter(e=>(e.t<=rng.to) && ((e.t_end||e.t)>=rng.from));
  if(histSelectedEvent && !events.includes(histSelectedEvent)) histSelectedEvent=null;
  byId("histEmpty").style.display="none";
  byId("histContent").style.display="block";
  byId("histmeta").textContent=rng.idx.length+" samples · "+new Date(rng.from*1000).toLocaleString()+" → "+new Date(rng.to*1000).toLocaleString()+" · "+events.length+" event(s)";
  renderHistEvents(events,rng);
  renderHistCharts(rng.idx,rng,events);
}
function renderHistEvents(events,rng){
  const legend=byId("histEventLegend");
  legend.innerHTML='<span><i class="ev-reboot"></i>Reboot</span><span><i class="ev-memoria"></i>Memory/Swap</span><span><i class="ev-disco"></i>Disk/CPU</span><span><i class="ev-temperatura"></i>Temperature</span><span><i class="ev-carga"></i>Load</span>';
  const strip=byId("histEventStrip"); strip.innerHTML=""; hideHistTip();
  const span=Math.max(1,rng.to-rng.from);
  if(!events.length){
    const sp=document.createElement("span"); sp.className="muted small"; sp.style.cssText="position:absolute;left:8px;top:5px"; sp.textContent="No events in range"; strip.appendChild(sp);
  } else {
    const sorted=events.slice().sort((a,b)=>a.t-b.t);
    const clusters=[];
    for(const ev of sorted){
      const pct=Math.max(0.5,Math.min(99.5,(ev.t-rng.from)/span*100));
      const last=clusters[clusters.length-1];
      if(last && Math.abs(pct-last.pct) < 1.8){ const n=last.events.length; last.events.push(ev); last.pct=(last.pct*n + pct)/(n+1); }
      else clusters.push({pct, events:[ev]});
    }
    for(const cl of clusters){
      const ev=cl.events[0];
      const m=document.createElement("span");
      m.className="hist-ev-mark ev-"+ev.type+(cl.events.length>1?" cluster":"");
      m.style.left=cl.pct+"%";
      if(cl.events.length>1) m.textContent=String(cl.events.length);
      m.tabIndex=0; m.setAttribute("role","button");
      m.setAttribute("aria-label",(cl.events.length>1?cl.events.length+" events at ":"Event at ")+new Date(ev.t*1000).toLocaleString());
      const tipHtml=()=>cl.events.map(e=>{
        let html="<b>"+histEsc(e.title)+"</b><br>"+new Date(e.t*1000).toLocaleString();
        if(e.t_end&&e.t_end>e.t) html+=" → "+new Date(e.t_end*1000).toLocaleString();
        html+="<br>"+histEsc(e.detail); if(e.count>1) html+="<br>("+e.count+" samples)";
        return html;
      }).join("<hr style='border:0;border-top:1px solid #30465a;margin:4px 0'>");
      m.onpointermove=(e)=>showHistTip(tipHtml(),e.clientX,e.clientY);
      m.onpointerdown=(e)=>showHistTip(tipHtml(),e.clientX,e.clientY);
      m.onpointerleave=hideHistTip;
      m.onfocus=()=>{ const r=m.getBoundingClientRect(); showHistTip(tipHtml(), r.left+r.width/2, r.bottom); };
      m.onblur=hideHistTip;
      strip.appendChild(m);
    }
  }
  const box=byId("histEvents"); box.innerHTML="";
  if(!events.length){
    const d=document.createElement("div"); d.className="hist-ev-row muted"; d.textContent="No reboots/alerts in range."; box.appendChild(d); return;
  }
  for(const ev of events){
    const row=document.createElement("div");
    row.className="hist-ev-row"+(histSelectedEvent===ev?" selected":"");
    row.tabIndex=0; row.setAttribute("role","button");
    row.setAttribute("aria-label","Highlight event: "+ev.title);
    const select=()=>{
      histSelectedEvent = (histSelectedEvent===ev) ? null : ev;
      hideHistTip();
      renderHistEvents(events,rng);
      renderHistCharts(rng.idx,rng,events);
    };
    row.onclick=select;
    row.onkeydown=(e)=>{ if(e.key==="Enter"||e.key===" "){ e.preventDefault(); select(); } };
    const dot=document.createElement("span"); dot.style.cssText="display:inline-block;width:8px;height:8px;border-radius:2px;transform:rotate(45deg);background:"+(HIST_COLORS[ev.type]||"#8ba0b6")+";flex:0 0 auto";
    const tm=document.createElement("span"); tm.className="etime"; tm.textContent=new Date(ev.t*1000).toLocaleString();
    const title=document.createElement("span"); title.className="etitle"; title.textContent=ev.title;
    const det=document.createElement("span"); det.className="edetail"; det.textContent=ev.detail+(ev.count>1?" ("+ev.count+" samples)":"");
    row.appendChild(dot); row.appendChild(tm); row.appendChild(title); row.appendChild(det); box.appendChild(row);
  }
}
function renderHistCharts(idx,rng,events){
  const box=byId("histCharts"); box.innerHTML=""; histInstances=[]; hideHistTip();
  for(const cfg of HIST_CHARTS){
    const div=document.createElement("div"); div.className="chartbox";
    const h=document.createElement("h3"); h.textContent=cfg.title;
    const hint=document.createElement("span"); hint.textContent=""; h.appendChild(hint);
    const cv=document.createElement("canvas"); cv.className="chart";
    cv.setAttribute("role","img");
    div.appendChild(h); div.appendChild(cv); box.appendChild(div);
    const inst={cfg,cv,idx,rng,events}; histInstances.push(inst);
    cv.addEventListener("pointermove",e=>histChartMove(inst,e));
    cv.addEventListener("pointerdown",e=>histChartMove(inst,e));
    cv.addEventListener("pointerleave",()=>{ hideHistTip(); drawHistChart(inst,null); });
    cv.addEventListener("pointercancel",()=>{ hideHistTip(); drawHistChart(inst,null); });
    drawHistChart(inst,null);
  }
}
function niceStep(raw){
  const mag=Math.pow(10,Math.floor(Math.log10(raw)));
  const n=raw/mag;
  const f=n<=1?1:n<=2?2:n<=2.5?2.5:n<=5?5:10;
  return f*mag;
}
function niceTick(v,step){
  let dec=0;
  if(step<1) dec=Math.abs(step*10-Math.round(step*10))>1e-9?2:1;
  return v.toFixed(dec).replace(/\.0+$/,"").replace(/(\.\d*[1-9])0+$/,"$1");
}
function niceAxis(vals,threshold,minBase){
  let mx=0; for(const v of vals) if(v!=null&&v>mx) mx=v;
  let target=Math.max(mx*1.1,minBase||1);
  // Only expand the axis for the alert threshold when it is reasonably close to the data;
  // otherwise a far-away alert (e.g. swap 50% with 10% usage) would flatten the chart.
  if(threshold!=null && threshold>target && threshold<=target*1.5) target=threshold*1.08;
  if(!(target>0)) target=1;
  const step=niceStep(target/5);
  const maxV=Math.ceil(target/step-1e-9)*step;
  return {maxV,step};
}
function drawHistChart(inst,hoverIdx){
  const {cfg,cv,idx,rng,events}=inst, s=histData.series;
  const rect=cv.getBoundingClientRect(); const w=Math.max(280,Math.floor(rect.width||300)), h=190, dpr=window.devicePixelRatio||1;
  cv.setAttribute("aria-label", cfg.title+" from "+new Date(rng.from*1000).toLocaleString()+" to "+new Date(rng.to*1000).toLocaleString());
  if(cv.width!==Math.round(w*dpr)||cv.height!==Math.round(h*dpr)){ cv.width=Math.round(w*dpr); cv.height=Math.round(h*dpr); }
  const ctx=cv.getContext("2d"); ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
  const ml=44,mr=12,mt=18,mb=26,pw=w-ml-mr,ph=h-mt-mb;
  const span=Math.max(1,rng.to-rng.from);
  const xs=idx.map(i=>s.t[i]), vals=idx.map(i=>s[cfg.key][i]);
  let maxV=cfg.max, step;
  if(maxV==null){ const ax=niceAxis(vals,cfg.threshold,cfg.unit==="%"?10:0.5); maxV=ax.maxV; step=ax.step; }
  if(!(maxV>0)) maxV=1;
  if(!step) step=maxV/4;
  const xpos=t=>ml+(t-rng.from)/span*pw, ypos=v=>mt+ph-Math.max(0,Math.min(1,v/maxV))*ph;
  ctx.font="10px ui-monospace,Menlo,monospace";
  const nt=Math.max(1,Math.round(maxV/step));
  for(let i=0;i<=nt;i++){
    const v=i*step, y=ypos(v);
    ctx.strokeStyle="#1b2a38"; ctx.lineWidth=1; ctx.beginPath(); ctx.moveTo(ml,y); ctx.lineTo(w-mr,y); ctx.stroke();
    ctx.fillStyle="#65798d"; ctx.textAlign="right"; ctx.textBaseline="middle";
    ctx.fillText(niceTick(v,step)+(cfg.unit||""),ml-6,y);
  }
  ctx.fillStyle="#65798d"; ctx.textBaseline="top";
  const xDiv = w < 480 ? 1 : 3;
  for(let i=0;i<=xDiv;i++){ const t=rng.from+span*i/xDiv, x=ml+pw*i/xDiv; ctx.textAlign=(i===0?"left":i===xDiv?"right":"center"); ctx.fillText(fmtAxisTime(t,span),x,h-mb+6); }
  if(cfg.threshold!=null&&cfg.threshold<=maxV){
    const y=ypos(cfg.threshold); ctx.strokeStyle="rgba(241,165,58,.45)"; ctx.setLineDash([5,4]); ctx.beginPath(); ctx.moveTo(ml,y); ctx.lineTo(w-mr,y); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle="rgba(241,165,58,.9)"; ctx.textAlign="right"; ctx.textBaseline="bottom"; ctx.fillText("alert "+cfg.threshold+(cfg.unit||""),w-mr-4,y-2);
  }
  for(const ev of events){
    const x=xpos(ev.t); if(x<ml||x>w-mr) continue;
    const col=HIST_COLORS[ev.type]||"#8ba0b6";
    const selected = !!(histSelectedEvent && histSelectedEvent.t===ev.t && histSelectedEvent.title===ev.title);
    if(selected){
      ctx.fillStyle=hexToRgba(col,0.14); ctx.fillRect(x-5,mt,10,ph);
    }
    ctx.strokeStyle=hexToRgba(col, selected?0.95 : (ev.severity==="crit"?0.6:0.3));
    ctx.lineWidth=selected?2:1;
    ctx.setLineDash(selected?[]:[2,4]); ctx.beginPath(); ctx.moveTo(x,mt); ctx.lineTo(x,mt+ph); ctx.stroke(); ctx.setLineDash([]); ctx.lineWidth=1;
    ctx.fillStyle=col; ctx.beginPath(); ctx.moveTo(x,mt-2); ctx.lineTo(x-4,mt-8); ctx.lineTo(x+4,mt-8); ctx.closePath(); ctx.fill();
  }
  const segs=[]; let cur=[], any=false;
  for(let k=0;k<idx.length;k++){
    const v=vals[k];
    if(v==null){ if(cur.length){segs.push(cur);cur=[];} continue; }
    any=true; cur.push({x:xpos(xs[k]),y:ypos(v),k});
  }
  if(cur.length) segs.push(cur);
  if(!any){ ctx.fillStyle="#65798d"; ctx.textAlign="center"; ctx.textBaseline="middle"; ctx.fillText(cfg.empty||"no data in range",ml+pw/2,mt+ph/2); }
  for(const seg of segs){
    if(seg.length>1){
      const grad=ctx.createLinearGradient(0,mt,0,mt+ph); grad.addColorStop(0,hexToRgba(cfg.color,0.28)); grad.addColorStop(1,hexToRgba(cfg.color,0.02));
      ctx.beginPath(); ctx.moveTo(seg[0].x,mt+ph); for(const p of seg) ctx.lineTo(p.x,p.y); ctx.lineTo(seg[seg.length-1].x,mt+ph); ctx.closePath(); ctx.fillStyle=grad; ctx.fill();
      ctx.beginPath(); ctx.moveTo(seg[0].x,seg[0].y); for(let j=1;j<seg.length;j++) ctx.lineTo(seg[j].x,seg[j].y); ctx.strokeStyle=cfg.color; ctx.lineWidth=2; ctx.lineJoin="round"; ctx.lineCap="round"; ctx.stroke();
    }
    if(seg.length<=60){
      for(const p of seg){ ctx.beginPath(); ctx.arc(p.x,p.y,2.2,0,Math.PI*2); ctx.fillStyle="#0c1117"; ctx.fill(); ctx.strokeStyle=cfg.color; ctx.lineWidth=1.5; ctx.stroke(); }
    }
  }
  if(hoverIdx!=null && hoverIdx>=0 && hoverIdx<idx.length){
    const t=xs[hoverIdx], v=vals[hoverIdx], x=xpos(t);
    ctx.strokeStyle="rgba(231,238,246,.35)"; ctx.lineWidth=1; ctx.setLineDash([3,3]); ctx.beginPath(); ctx.moveTo(x,mt); ctx.lineTo(x,mt+ph); ctx.stroke(); ctx.setLineDash([]);
    if(v!=null){ const y=ypos(v); ctx.beginPath(); ctx.arc(x,y,4.5,0,Math.PI*2); ctx.fillStyle=cfg.color; ctx.fill(); ctx.strokeStyle="#0c1117"; ctx.lineWidth=2; ctx.stroke(); }
  }
  inst.geo={ml,mr,mt,mb,pw,ph,w,h,xpos,ypos,span,idx,vals};
}
function histChartMove(inst,e){
  const g=inst.geo; if(!g) return;
  const rect=inst.cv.getBoundingClientRect(), x=e.clientX-rect.left, y=e.clientY-rect.top;
  if(x<g.ml-6||x>g.ml+g.pw+6||y<g.mt-6||y>g.mt+g.ph+6){ hideHistTip(); drawHistChart(inst,null); return; }
  const s=histData.series; let best=0,bd=Infinity;
  for(let k=0;k<g.idx.length;k++){ const px=g.xpos(s.t[g.idx[k]]), d=Math.abs(px-x); if(d<bd){bd=d;best=k;} }
  if(bd>30){ hideHistTip(); drawHistChart(inst,null); return; }
  drawHistChart(inst,best);
  const i=g.idx[best], t=s.t[i], v=s[inst.cfg.key][i];
  let html="<b>"+histEsc(inst.cfg.title)+"</b><br>"+new Date(t*1000).toLocaleString()+"<br>"+inst.cfg.fmt(v);
  if(inst.cfg.extra){ const ex=inst.cfg.extra(i,s); if(ex) html+="<br>"+histEsc(ex); }
  const near=inst.events.filter(ev=>Math.abs(ev.t-t)<=900);
  if(near.length){ html+='<br><span style="color:#8ba0b6">Event: '+histEsc(near[0].title)+"</span>"; }
  showHistTip(html,e.clientX,e.clientY);
}
byId("btnHistApply").onclick=()=>{ if(histData) renderHistory(); };
byId("btnHistReset").onclick=()=>{ if(histData){ const r=histFullRange(); if(r[0]!=null){ byId("histFrom").value=tsToLocalInput(r[0],false); byId("histTo").value=tsToLocalInput(r[1],true); } histSelectedEvent=null; renderHistory(); } };
byId("btnHistReload").onclick=()=>loadHistory(true);
byId("btnHistCsv").onclick=()=>{
  if(!histData || !histData.series.t.length){ toast("No history data to export", false); return; }
  const s=histData.series, rng=histFilterRange();
  if(!rng.idx.length){ toast("No samples in the selected range", false); return; }
  const cols=["epoch","iso_time","cpu_pct","mem_pct","swap_pct","disk_pct","temp_c","load1"];
  const lines=[cols.join(",")];
  for(const i of rng.idx){
    lines.push([s.t[i], new Date(s.t[i]*1000).toISOString(),
      s.cpu[i]==null?"":s.cpu[i], s.mem[i]==null?"":s.mem[i], s.swap[i]==null?"":s.swap[i],
      s.disk[i]==null?"":s.disk[i], s.temp[i]==null?"":s.temp[i], s.load[i]==null?"":s.load[i]].join(","));
  }
  const blob=new Blob([lines.join("\n")+"\n"],{type:"text/csv;charset=utf-8"});
  const url=URL.createObjectURL(blob);
  const a=document.createElement("a");
  a.href=url; a.download="cybook-history-"+new Date().toISOString().slice(0,19).replace(/[:T]/g,"-")+".csv";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
for(const id of ["histFrom","histTo"]) byId(id).addEventListener("keydown",e=>{ if(e.key==="Enter"){ e.preventDefault(); if(histData) renderHistory(); }});
window.addEventListener("resize",()=>{ if(histData && byId("tab-history").classList.contains("active")) histInstances.forEach(inst=>drawHistChart(inst,null)); });

// ---------- Tabs ----------
function switchTab(name){
  if(!["dashboard","processes","shell","files","history"].includes(name)) name="dashboard";
  document.querySelectorAll(".tabpanel").forEach(p=>{
    const on = p.id==="tab-"+name;
    p.classList.toggle("active", on);
    p.setAttribute("aria-hidden", on ? "false" : "true");
  });
  document.querySelectorAll(".tabbtn").forEach(b=>{
    const on = b.dataset.tab===name;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  closeMenu();
  if(name==="shell"){ if(!shellSid) shellSetStatus("not connected"); syncShellButtons(); }
  else if(name==="files"){ filesLoad(curPath); }
  else if(name==="history"){ if(!histLoaded) loadHistory(false); }
}
document.querySelectorAll(".tabbtn").forEach((b,i,arr)=>{
  b.onclick=()=>switchTab(b.dataset.tab);
  b.addEventListener("keydown", e=>{
    if(e.key==="ArrowRight" || e.key==="ArrowLeft"){
      e.preventDefault();
      const n=arr[(i+(e.key==="ArrowRight"?1:-1)+arr.length)%arr.length];
      n.focus(); n.click();
    }
  });
});
window.addEventListener("hashchange",()=>{
  const h=(location.hash||"").replace(/^#/,"");
  switchTab(h || "dashboard");
});

// ---------- Refresh ----------
async function refresh(){
  if(loading) return;
  loading=true;
  try{
    const r=await fetch("/api/status",{cache:"no-store"});
    if(!r.ok) throw new Error("HTTP "+r.status);
    render(await r.json());
  }catch(e){
    byId("hostline").textContent = "no response from server: "+e;
  }finally{ loading=false; }
}
async function tick(){
  if(!paused && !document.hidden) await refresh();
  setTimeout(tick, REFRESH_MS);
}
document.addEventListener("visibilitychange",()=>{ if(!document.hidden && !paused) refresh(); });
byId("btnRefresh").onclick=()=>refresh();
byId("btnPause").onclick=()=>{
  paused=!paused;
  byId("btnPause").textContent = paused ? "Resume" : "Pause";
  byId("livedot").className = "live"+(paused?" paused":"");
  if(!paused) refresh();
};
let systemBusy=false;
async function systemAction(action){
  if(systemBusy) return;
  const isReboot=(action==="reboot");
  const ok = await uiConfirm(
    isReboot
      ? "Reboot the Cybook now?<br><br>AdGuard will be stopped safely, data will be flushed to the SD card and the server will reboot (DNS/portal will be down for ~40 s)."
      : "Shut down the Cybook now?<br><br>AdGuard will be stopped safely, data will be flushed to the SD card and power will be cut. To turn it on again, use the power button.",
    {title: isReboot ? "Reboot Cybook" : "Shut down Cybook", danger:true, okLabel: isReboot ? "Reboot now" : "Shut down now"}
  );
  if(!ok) return;
  systemBusy=true; paused=true;
  byId("btnPause").textContent="Resume";
  byId("livedot").className="live paused";
  byId("btnPower").disabled=true; byId("btnRefresh").disabled=true;
  byId("hostline").textContent = isReboot ? "Rebooting... wait and reload the page" : "Shutting down safely...";
  try{
    const r=await apiPost("/api/system/action",{action:action,confirm:true});
    const j=await r.json().catch(()=>({}));
    if(!r.ok || !j.ok) throw new Error(j.error||("HTTP "+r.status));
    if(isReboot){
      toast("Rebooting... wait ~40 s", true);
      setTimeout(()=>{ location.reload(); }, 40000);
    }else{
      toast("Shutting down... you can close this page.", true);
    }
  }catch(e){
    systemBusy=false; paused=false;
    byId("btnPause").textContent="Pause"; byId("livedot").className="live";
    byId("btnPower").disabled=false; byId("btnRefresh").disabled=false;
    byId("hostline").textContent="failed to request action: "+e.message;
    toast("Error: "+e.message, false);
  }
}
byId("btnPower").onclick=()=>{
  showMenu(byId("btnPower"), [
    {note:"Power options"},
    {label:"Reboot", onClick:()=>systemAction("reboot")},
    {label:"Shut down", danger:true, onClick:()=>systemAction("poweroff")}
  ]);
};
async function svcAction(service, action, name){
  if(svcBusy.has(service)) return;
  const labels={start:"Start", stop:"Stop", restart:"Restart"};
  let extra="";
  if(service==="adguard" && action==="stop") extra="<br><br>This also stops DNS (port 53) and the whole AdGuard Home service.";
  const ok = await uiConfirm("<b>"+(labels[action]||action)+" "+escHtml(name)+"</b>?"+extra,
    {title:(labels[action]||action)+" service", danger:(action==="stop"||action==="restart"), okLabel:labels[action]||action});
  if(!ok) return;
  svcBusy.add(service);
  if(lastData) renderServices(lastData.services||[], location.hostname||"127.0.0.1");
  try{
    const r=await apiPost("/api/service/action",{service:service,action:action,confirm:true});
    const j=await r.json().catch(()=>({}));
    if(!r.ok || !j.ok) throw new Error(j.error||("HTTP "+r.status));
    toast(j.message||(name+": "+action+" ok"), true);
    if(service==="portal" && action==="restart"){
      byId("hostline").textContent="Restarting the portal... wait and reload the page";
      setTimeout(()=>{ location.reload(); }, 4000);
    } else {
      await refresh();
    }
  }catch(e){ toast("Error: "+e.message, false); }
  finally{
    svcBusy.delete(service);
    if(lastData) renderServices(lastData.services||[], location.hostname||"127.0.0.1");
  }
}
function fmtSpeed(v){ return (v==null) ? "—" : Number(v).toFixed(1); }
function renderSpeed(st){
  const el=byId("speedout"), meta=byId("speedmeta"), b=byId("btnSpeed");
  if(!el || !b) return;
  if(st && st.running){ el.textContent="testing..."; meta.textContent="download/upload in progress"; b.disabled=true; return; }
  const r=st && st.result;
  if(!r){ el.textContent="not tested"; meta.textContent=""; b.disabled=false; return; }
  if(r.error || (r.down_mbps==null && r.up_mbps==null)){
    el.textContent="failed";
    meta.textContent=r.error || (r.warnings||[]).join(", ") || "";
    b.disabled=false; return;
  }
  el.textContent="↓ "+fmtSpeed(r.down_mbps)+" Mbps · ↑ "+fmtSpeed(r.up_mbps)+" Mbps";
  const parts=[];
  if(r.latency_ms!=null) parts.push("latency "+Math.round(r.latency_ms)+" ms");
  if(r.down_mbs!=null) parts.push("↓ "+Number(r.down_mbs).toFixed(1)+" MB/s");
  if(r.warnings && r.warnings.length) parts.push(r.warnings.join(", "));
  if(r.time) parts.push(new Date(r.time*1000).toLocaleTimeString());
  meta.textContent=parts.join(" · ");
  b.disabled=false;
}
async function runSpeedtest(){
  const b=byId("btnSpeed"); if(b.disabled) return;
  b.disabled=true; byId("speedout").textContent="testing..."; byId("speedmeta").textContent="download/upload in progress";
  try{
    const r=await apiPost("/api/speedtest");
    const j=await r.json().catch(()=>({}));
    if(!r.ok || !j.ok) throw new Error(j.error||("HTTP "+r.status));
    renderSpeed({running:false,result:j.result});
    if(j.result && j.result.ok) toast("Internet: ↓ "+fmtSpeed(j.result.down_mbps)+" Mbps · ↑ "+fmtSpeed(j.result.up_mbps)+" Mbps", true);
    else toast("Test failed: "+((j.result&&j.result.error)||"no response"), false);
  }catch(e){ b.disabled=false; byId("speedout").textContent="failed"; byId("speedmeta").textContent=e.message; toast("Test failed: "+e.message,false); }
}
byId("btnSpeed").onclick=runSpeedtest;
byId("filter").addEventListener("input",()=>{ if(lastData) updateProcesses(lastData); });
document.addEventListener("keydown", e=>{ if(e.key==="Escape" && openMenuEl){ closeMenu(); } });
(function(){
  const h=(location.hash||"").replace(/^#/,"");
  switchTab(h || "dashboard");
})();
syncShellButtons();
tick();
</script></body></html>
""".encode("utf-8")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _authorized(self):
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(hdr[6:].strip()).decode("utf-8", "replace")
        except Exception:
            return False
        user, sep, pw = raw.partition(":")
        if not sep:
            return False
        return hmac.compare_digest(user, PORTAL_USER) and hmac.compare_digest(pw, PORTAL_PASSWORD)

    def _require_auth(self):
        if self._authorized():
            return True
        body = b"authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Cybook Portal", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass
        return False

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _read_json(self, limit=65536):
        n = int(self.headers.get("Content-Length", "0"))
        if n < 0 or n > limit:
            raise ValueError("invalid body")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode() or "{}")

    def _download(self, reqpath):
        try:
            rp = _safe_path(reqpath)
            if not os.path.isfile(rp):
                self._json(404, {"error": "file not found"}); return
            st = os.stat(rp)
            name = os.path.basename(rp)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
            self.send_header("Content-Length", str(st.st_size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(rp, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except Exception as e:
            try:
                self._json(400, {"error": str(e)})
            except Exception:
                pass

    def do_GET(self):
        if self.path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if not self._require_auth():
            return
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif u.path in ("/api", "/api/status"):
            try:
                self._send(200, json.dumps(collect_status_cached()).encode(), "application/json")
            except Exception as e:
                self._json(500, {"error": str(e)})
        elif u.path == "/api/battery":
            try:
                b = batt.read_battery(); b.pop("raw", None)
                self._send(200, json.dumps(b).encode(), "application/json")
            except Exception as e:
                self._json(500, {"error": str(e)})
        elif u.path == "/api/speedtest":
            self._json(200, _speed_view())
        elif u.path == "/api/history":
            try:
                def arg_ts(name):
                    v = qs.get(name, [""])[0].strip()
                    if not v:
                        return None
                    try:
                        return float(v)
                    except Exception:
                        return None
                self._json(200, _history_load(arg_ts("from"), arg_ts("to")))
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
        elif u.path == "/api/files":
            try:
                p = qs.get("path", ["/"])[0]
                self._json(200, _list_dir(p))
            except Exception as e:
                self._json(400, {"error": str(e)})
        elif u.path == "/api/files/download":
            self._download(qs.get("path", [""])[0])
        elif u.path == "/api/shell/output":
            sid = qs.get("id", [""])[0]
            try:
                off = int(qs.get("offset", ["0"])[0])
            except ValueError:
                off = 0
            with _sessions_lock:
                sess = _sessions.get(sid)
            if not sess:
                self._json(404, {"error": "session not found", "alive": False}); return
            data, new_off = sess.read_since(off)
            self._json(200, {"ok": True, "data": data.decode("utf-8", "replace"),
                             "offset": new_off, "alive": sess.alive})
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._require_auth():
            return
        if self.headers.get("X-Requested-With") != "cybook-portal":
            self.close_connection = True
            self._json(403, {"ok": False, "error": "missing request header"})
            return
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/api/speedtest":
                try:
                    res = _speedtest_run()
                    self._json(200, {"ok": True, "result": res})
                except RuntimeError as e:
                    self._json(409, {"ok": False, "error": str(e)})
            elif u.path == "/api/service/action":
                data = self._read_json()
                service = str(data.get("service", ""))
                action = str(data.get("action", ""))
                if service not in SERVICE_ACTIONS or action not in SERVICE_ACTIONS[service]:
                    self._json(400, {"ok": False, "error": "invalid service or action"}); return
                if not data.get("confirm"):
                    self._json(400, {"ok": False, "error": "confirmation required"}); return
                try:
                    msg = _svc_action(service, action)
                    self._json(200, {"ok": True, "service": service, "action": action, "message": msg})
                except ValueError as e:
                    self._json(400, {"ok": False, "error": str(e)})
                except RuntimeError as e:
                    code = 409 if "in progress" in str(e) else 500
                    self._json(code, {"ok": False, "error": str(e)})
            elif u.path == "/api/kill":
                data = self._read_json()
                pid = int(data.get("pid"))
                sig = int(data.get("signal", 15))
                if sig not in (15, 9):
                    self._json(400, {"ok": False, "error": "allowed signal: 15 or 9"}); return
                if pid <= 1 or pid == os.getpid():
                    self._json(403, {"ok": False, "error": "protected PID"}); return
                if not os.path.exists("/proc/%d" % pid):
                    self._json(404, {"ok": False, "error": "process not found"}); return
                os.kill(pid, sig)
                self._json(200, {"ok": True, "pid": pid, "signal": sig})
            elif u.path == "/api/shell/open":
                with _sessions_lock:
                    for sid in list(_sessions.keys()):
                        s = _sessions[sid]
                        if (not s.alive) or (time.time() - s.last_active > 900):
                            try: s.close()
                            except Exception: pass
                            _sessions.pop(sid, None)
                    if len(_sessions) >= 5:
                        sid0, s0 = next(iter(_sessions.items()))
                        try: s0.close()
                        except Exception: pass
                        _sessions.pop(sid0, None)
                    sess = ShellSession()
                    _sessions[sess.id] = sess
                self._json(200, {"ok": True, "id": sess.id})
            elif u.path == "/api/shell/input":
                data = self._read_json(limit=131072)
                sid = data.get("id", "")
                with _sessions_lock:
                    sess = _sessions.get(sid)
                if not sess:
                    self._json(404, {"ok": False, "error": "session not found"}); return
                ok = sess.write(data.get("data", ""))
                self._json(200 if ok else 400, {"ok": ok})
            elif u.path == "/api/shell/close":
                data = self._read_json()
                sid = data.get("id", "")
                with _sessions_lock:
                    sess = _sessions.pop(sid, None)
                if sess:
                    sess.close()
                self._json(200, {"ok": True})
            elif u.path == "/api/files/mkdir":
                data = self._read_json()
                parent = _safe_path(data.get("path", "/"))
                name = data.get("name", "")
                if not name or "/" in name or name in (".", ".."):
                    raise ValueError("invalid name")
                target = os.path.join(parent, name)
                os.mkdir(target)
                self._json(200, {"ok": True, "path": target})
            elif u.path == "/api/files/delete":
                data = self._read_json()
                if not data.get("confirm"):
                    raise ValueError("confirmation required")
                try:
                    _delete_path(data.get("path", ""), data.get("typed", ""))
                except PermissionError as e:
                    self._json(403, {"ok": False, "error": str(e)}); return
                self._json(200, {"ok": True})
            elif u.path == "/api/system/action":
                data = self._read_json()
                action = str(data.get("action", ""))
                if action == "shutdown":
                    action = "poweroff"
                if action not in ("reboot", "poweroff"):
                    self._json(400, {"ok": False, "error": "invalid action (reboot|poweroff)"}); return
                if not data.get("confirm"):
                    self._json(400, {"ok": False, "error": "confirmation required"}); return
                with _power_lock:
                    if _power_state["busy"]:
                        self._json(409, {"ok": False, "error": "an action is already in progress"}); return
                    _power_state["busy"] = True
                self._json(200, {"ok": True, "action": action, "message": "action scheduled"})
                threading.Thread(target=_run_system_action, args=(action,), daemon=True).start()
            elif u.path == "/api/files/upload":
                parent = _safe_path(qs.get("path", ["/"])[0])
                name = qs.get("name", [""])[0]
                if not name or "/" in name or "\x00" in name or name in (".", ".."):
                    raise ValueError("invalid name")
                if not os.path.isdir(parent):
                    raise FileNotFoundError("directory not found")
                cl = int(self.headers.get("Content-Length", "0"))
                if cl < 0:
                    raise ValueError("invalid size")
                target = os.path.join(parent, name)
                tmp = os.path.join(parent, ".upload-" + os.urandom(4).hex() + ".part")
                written = 0
                try:
                    with open(tmp, "wb") as f:
                        remaining = cl
                        while remaining > 0:
                            chunk = self.rfile.read(min(65536, remaining))
                            if not chunk:
                                break
                            f.write(chunk); remaining -= len(chunk); written += len(chunk)
                    os.replace(tmp, target)
                except Exception:
                    try: os.remove(tmp)
                    except Exception: pass
                    raise
                self._json(200, {"ok": True, "path": target, "size": written})
            else:
                self._send(404, b"not found", "text/plain")
        except Exception as e:
            try:
                self._json(400, {"ok": False, "error": str(e)})
            except Exception:
                pass


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    srv = Server(("0.0.0.0", PORT), Handler)
    print("Health dashboard at http://0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
