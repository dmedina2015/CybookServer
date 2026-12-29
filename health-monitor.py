#!/usr/bin/env python3
"""Persistent Cybook monitor.

1) /root/health-monitor.log (JSONL): every 30 s records battery (AXP209),
   CPU/SoC temperature, Wi-Fi, AdGuard (DNS/UI/RSS), Tailscale (status/RSS),
   memory and load.
   Rotation by size (5 MiB, keeps .1 and .2).

2) /root/resource-monitor.log (JSONL): every 15 min records a snapshot of
   CPU (1 s delta), load, memory, swap, disk and temperature. Rotates every
   5 days (keeps .1 and .2).
"""
import glob
import json
import os
import random
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, "/root")
try:
    import battery as axp
except Exception:
    axp = None

HEALTH_LOG = os.environ.get("HEALTH_LOG", "/root/health-monitor.log")
HEALTH_MAX_BYTES = int(os.environ.get("HEALTH_MAX_BYTES", str(5 * 1024 * 1024)))
INTERVAL = int(os.environ.get("HEALTH_INTERVAL", "30"))

RESOURCE_LOG = os.environ.get("RESOURCE_LOG", "/root/resource-monitor.log")
RESOURCE_INTERVAL = int(os.environ.get("RESOURCE_INTERVAL", "900"))
RESOURCE_ROTATE_DAYS = float(os.environ.get("RESOURCE_ROTATE_DAYS", "5"))
RESOURCE_KEEP = int(os.environ.get("RESOURCE_KEEP", "2"))  # .1 and .2

TS_SOCK = "/var/run/tailscale/tailscaled.sock"
DNS_NAME = "example.com"


def utcnow():
    return datetime.now(timezone.utc)


def iso_now():
    return utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def append_line(path, obj):
    with open(path, "a") as f:
        f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def rotate_health():
    try:
        if os.path.exists(HEALTH_LOG) and os.path.getsize(HEALTH_LOG) >= HEALTH_MAX_BYTES:
            if os.path.exists(HEALTH_LOG + ".1"):
                os.replace(HEALTH_LOG + ".1", HEALTH_LOG + ".2")
            os.replace(HEALTH_LOG, HEALTH_LOG + ".1")
    except Exception:
        pass


def _first_entry_time(path):
    try:
        with open(path) as f:
            line = f.readline()
        if line.strip():
            t = json.loads(line).get("t")
            if t:
                return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        pass
    return None


def rotate_resource_if_due():
    """Rotate when the current block spans >= 5 days (based on the first sample)."""
    try:
        if not os.path.exists(RESOURCE_LOG):
            return
        first = _first_entry_time(RESOURCE_LOG)
        if first is None:
            return
        if time.time() - first < RESOURCE_ROTATE_DAYS * 86400:
            return
        # shift .N-1 -> .N ... .1 -> .2 (and discard the oldest)
        for i in range(RESOURCE_KEEP, 1, -1):
            src = "%s.%d" % (RESOURCE_LOG, i - 1)
            dst = "%s.%d" % (RESOURCE_LOG, i)
            if os.path.exists(src):
                os.replace(src, dst)
        os.replace(RESOURCE_LOG, RESOURCE_LOG + ".1")
    except Exception:
        pass


def read_uptime():
    try:
        return round(float(open("/proc/uptime").read().split()[0]), 1)
    except Exception:
        return None


def meminfo():
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                parts = v.split()
                if parts:
                    try:
                        out[k] = int(parts[0])
                    except Exception:
                        pass
    except Exception:
        pass
    return out


def mem_avail_kb():
    return meminfo().get("MemAvailable")


def swap_used_kb():
    try:
        total = 0
        with open("/proc/swaps") as f:
            next(f)
            for line in f:
                parts = line.split()
                if len(parts) >= 4:
                    total += int(parts[3])
        return total
    except Exception:
        return None


def loadavg():
    try:
        with open("/proc/loadavg") as f:
            return f.read().split()[:3]
    except Exception:
        return None


def battery_probe():
    if axp is None:
        return {"ok": False, "err": "no_battery_py"}
    try:
        b = axp.read_battery()
        return {
            "ok": True,
            "pct": b.get("capacity"),
            "status": b.get("status"),
            "mv": b.get("voltage_mv"),
            "vbus": b.get("vbus"),
            "acin": b.get("acin"),
            "chg_ma": b.get("charge_current_ma"),
            "dis_ma": b.get("discharge_current_ma"),
            "health": b.get("health"),
        }
    except Exception as e:
        return {"ok": False, "err": str(e)}


def wifi_probe():
    info = {"operstate": None, "carrier": None, "connected": False, "ssid": None,
            "signal": None, "freq": None, "rx_bitrate": None, "tx_bitrate": None}
    try:
        info["operstate"] = open("/sys/class/net/wlan0/operstate").read().strip()
    except Exception:
        pass
    try:
        info["carrier"] = open("/sys/class/net/wlan0/carrier").read().strip()
    except Exception:
        pass
    try:
        out = subprocess.run(["iw", "dev", "wlan0", "link"],
                             capture_output=True, text=True, timeout=3).stdout
        if "Connected to" in out:
            info["connected"] = True
            for line in out.splitlines():
                s = line.strip()
                if s.startswith("SSID:"):
                    info["ssid"] = s.split(":", 1)[1].strip()
                elif s.startswith("freq:"):
                    info["freq"] = s.split(":", 1)[1].strip()
                elif s.startswith("signal:"):
                    info["signal"] = s.split(":", 1)[1].replace("dBm", "").strip()
                elif s.startswith("rx bitrate:"):
                    info["rx_bitrate"] = s.split(":", 1)[1].strip()
                elif s.startswith("tx bitrate:"):
                    info["tx_bitrate"] = s.split(":", 1)[1].strip()
    except Exception as e:
        info["err"] = type(e).__name__
    return info


def adguard_probe():
    res = {"ok": False}
    # Local DNS on port 53
    try:
        tid = random.randint(0, 65535)
        q = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        for part in DNS_NAME.split("."):
            q += bytes([len(part)]) + part.encode()
        q += b"\x00" + struct.pack(">HH", 1, 1)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(3.0)
        t0 = time.monotonic()
        s.sendto(q, ("127.0.0.1", 53))
        data, _ = s.recvfrom(2048)
        ms = round((time.monotonic() - t0) * 1000, 1)
        s.close()
        rcode = None
        an = 0
        if len(data) >= 12:
            _, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", data[:12])
            rcode = flags & 0xF
        res["dns_ok"] = (rcode == 0 and an > 0)
        res["dns_ms"] = ms
        res["dns_rcode"] = rcode
        res["dns_an"] = an
    except Exception as e:
        res["dns_ok"] = False
        res["dns_err"] = type(e).__name__
    # HTTP UI on port 3000
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2.0)
        rc = s.connect_ex(("127.0.0.1", 3000))
        s.close()
        res["ui3000"] = (rc == 0)
    except Exception:
        res["ui3000"] = False
    # AdGuardHome PID/RSS
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                cmd = open("/proc/%s/cmdline" % pid, "rb").read()
            except Exception:
                continue
            if b"AdGuardHome" in cmd:
                res["pid"] = int(pid)
                for line in open("/proc/%s/status" % pid):
                    if line.startswith("VmRSS:"):
                        res["rss_kb"] = int(line.split()[1])
                break
    except Exception:
        pass
    res["ok"] = bool(res.get("dns_ok")) and bool(res.get("ui3000"))
    return res


def _parse_chunked(body):
    out = b""
    rest = body
    while rest:
        line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            break
        try:
            n = int(line.split(b";")[0].strip(), 16)
        except Exception:
            return body
        if n == 0:
            break
        out += rest[:n]
        rest = rest[n + 2:]
    return out


def tailscale_probe():
    res = {"ok": False}
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(4.0)
        s.connect(TS_SOCK)
        req = (b"GET /localapi/v0/status HTTP/1.0\r\n"
               b"Host: local-tailscaled.sock\r\n\r\n")
        s.sendall(req)
        chunks = []
        while True:
            d = s.recv(65536)
            if not d:
                break
            chunks.append(d)
        s.close()
        data = b"".join(chunks)
        head, _, body = data.partition(b"\r\n\r\n")
        if b"transfer-encoding: chunked" in head.lower():
            body = _parse_chunked(body)
        j = json.loads(body)
        peers = j.get("Peer") or {}
        health = j.get("Health") or []
        res["state"] = j.get("BackendState")
        res["self_online"] = bool((j.get("Self") or {}).get("Online"))
        res["health"] = [str(h)[:160] for h in health]
        res["peers_total"] = len(peers)
        res["peers_online"] = sum(1 for p in peers.values() if p.get("Online"))
        res["peers_online_names"] = [p.get("HostName") for p in peers.values() if p.get("Online")]
        res["ok"] = (res["state"] == "Running" and res["self_online"] and not health)
    except Exception as e:
        res["ok"] = False
        res["err"] = type(e).__name__ + ":" + str(e)[:120]
    # tailscaled PID/RSS
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                cmd = open("/proc/%s/cmdline" % pid, "rb").read()
            except Exception:
                continue
            if b"tailscaled" in cmd:
                res["pid"] = int(pid)
                for line in open("/proc/%s/status" % pid):
                    if line.startswith("VmRSS:"):
                        res["rss_kb"] = int(line.split()[1])
                break
    except Exception:
        pass
    return res


def temp_probe():
    """Read all available temperature sensors.

    Primary `cpu_c` prefers a thermal zone whose type contains "cpu"; otherwise
    the first valid thermal zone / hwmon sensor is used. Values are °C rounded
    to 0.1. `sensors` keeps each sensor name so overheating can be correlated
    with the SoC/board sensor later.
    """
    sensors = {}
    cpu_c = None
    for p in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            raw = int(open(p).read().strip())
            v = raw / 1000.0 if raw > 1000 else float(raw)
            if not (-40.0 < v < 150.0):
                continue
            v = round(v, 1)
            zdir = os.path.dirname(p)
            try:
                key = open(os.path.join(zdir, "type")).read().strip()
            except Exception:
                key = os.path.basename(zdir)
            if not key:
                key = os.path.basename(zdir)
            sensors[key] = v
            if cpu_c is None or "cpu" in key.lower():
                cpu_c = v
        except Exception:
            pass
    for p in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_input")):
        try:
            raw = int(open(p).read().strip())
            v = raw / 1000.0 if raw > 1000 else float(raw)
            if not (-40.0 < v < 150.0):
                continue
            v = round(v, 1)
            hdir = os.path.dirname(p)
            base = os.path.basename(p).replace("_input", "")
            try:
                name = open(os.path.join(hdir, "name")).read().strip()
            except Exception:
                name = ""
            try:
                label = open(os.path.join(hdir, base + "_label")).read().strip()
            except Exception:
                label = ""
            key = label or name or base
            if key not in sensors:
                sensors[key] = v
            if cpu_c is None:
                cpu_c = v
        except Exception:
            pass
    return {"cpu_c": cpu_c, "sensors": sensors}


def read_cpu_jiffies():
    try:
        with open("/proc/stat") as f:
            for line in f:
                if line.startswith("cpu "):
                    vals = [int(x) for x in line.split()[1:]]
                    # user nice system idle iowait irq softirq steal guest guest_nice
                    while len(vals) < 8:
                        vals.append(0)
                    return vals[:8]
    except Exception:
        pass
    return None


def resource_snapshot():
    c0 = read_cpu_jiffies()
    time.sleep(1.0)
    c1 = read_cpu_jiffies()
    cpu = {}
    if c0 and c1 and len(c0) == len(c1):
        d = [max(0, b - a) for a, b in zip(c0, c1)]
        names = ["user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"]
        total = sum(d)
        if total > 0:
            # does user include nice? keep them separate; used = total - idle - iowait
            busy = total - d[3] - d[4]
            cpu["total_pct"] = round(100.0 * busy / total, 2)
            for name, val in zip(names, d):
                cpu[name + "_pct"] = round(100.0 * val / total, 2)
        else:
            cpu["total_pct"] = 0.0
    mi = meminfo()
    mt = mi.get("MemTotal", 0)
    mf = mi.get("MemFree", 0)
    ma = mi.get("MemAvailable", 0)
    mb = mi.get("Buffers", 0)
    mc = mi.get("Cached", 0)
    mem = {
        "total_kb": mt,
        "free_kb": mf,
        "available_kb": ma,
        "buffers_kb": mb,
        "cached_kb": mc,
        "used_kb": max(0, mt - ma) if ma else None,
        "used_pct": round(100.0 * (mt - ma) / mt, 2) if mt and ma else None,
    }
    st = mi.get("SwapTotal", 0)
    sf = mi.get("SwapFree", 0)
    sw = {
        "total_kb": st,
        "free_kb": sf,
        "used_kb": max(0, st - sf),
        "used_pct": round(100.0 * (st - sf) / st, 2) if st else None,
    }
    disk = {}
    try:
        sv = os.statvfs("/")
        dt = sv.f_blocks * sv.f_frsize
        df = sv.f_bavail * sv.f_frsize
        du = max(0, dt - df)
        disk = {
            "total_kb": dt // 1024,
            "free_kb": df // 1024,
            "used_kb": du // 1024,
            "used_pct": round(100.0 * du / dt, 2) if dt else None,
        }
    except Exception:
        pass
    tp = temp_probe()
    return {
        "t": iso_now(),
        "uptime_s": read_uptime(),
        "load": loadavg(),
        "cpu": cpu,
        "mem": mem,
        "swap": sw,
        "disk": disk,
        "temp_c": tp["cpu_c"],
        "temp_sensors": tp["sensors"],
    }


def write_resource():
    rotate_resource_if_due()
    append_line(RESOURCE_LOG, resource_snapshot())


def main():
    next_resource = time.monotonic()  # first sample immediately
    while True:
        if time.monotonic() >= next_resource:
            try:
                write_resource()
            except Exception:
                pass
            next_resource = time.monotonic() + RESOURCE_INTERVAL

        tp = temp_probe()
        entry = {
            "t": iso_now(),
            "uptime_s": read_uptime(),
            "load": loadavg(),
            "mem_avail_kb": mem_avail_kb(),
            "swap_used_kb": swap_used_kb(),
            "temp_c": tp["cpu_c"],
            "temp_sensors": tp["sensors"],
            "battery": battery_probe(),
            "wifi": wifi_probe(),
            "adguard": adguard_probe(),
            "tailscale": tailscale_probe(),
        }
        rotate_health()
        append_line(HEALTH_LOG, entry)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
