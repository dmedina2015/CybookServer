#!/usr/bin/env python3
"""Synchronize the system clock over SNTP/HTTP (the Cybook has no RTC).

Usage: /root/sntp-sync.py [--quiet] [--once]
Required before starting AdGuard Home: AdGuard v1.0.x wipes the whole
stats.db if started with the clock in 1970 (deleteOldUnits underflow).
Falls back to the HTTP Date header when UDP/123 is blocked or times out.
"""
import email.utils
import http.client
import socket
import ssl
import struct
import sys
import time

NTP_DELTA = 2208988800
SERVERS = [
    "162.159.200.1",    # time.cloudflare.com
    "216.239.35.0",     # time.google.com
    "162.159.200.123",  # time.cloudflare.com (alt)
    "pool.ntp.org",
]
HTTP_TIME_TARGETS = [
    ("1.1.1.1", 80, "one.one.one.one", False),
    ("speed.cloudflare.com", 443, "speed.cloudflare.com", True),
    ("www.cloudflare.com", 443, "www.cloudflare.com", True),
]


def query(host, timeout=1.5):
    addr = (socket.gethostbyname(host), 123)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t1 = time.time()
        s.sendto(b"\x23" + b"\x00" * 47, addr)  # LI=0 VN=4 Mode=3 (client)
        data, _ = s.recvfrom(64)
        t4 = time.time()
    finally:
        s.close()
    if len(data) < 48:
        raise ValueError("short response")
    stratum = data[1]
    mode = data[0] & 0x07
    if stratum == 0 or stratum >= 16 or mode != 4:
        raise ValueError("invalid stratum/mode: %d/%d" % (stratum, mode))
    sec, frac = struct.unpack("!II", data[40:48])
    if sec == 0:
        raise ValueError("transmit timestamp zero")
    t3 = sec - NTP_DELTA + frac / 4294967296.0
    target = t3 + (t4 - t1) / 2.0
    return target, t4, stratum


def query_http(host, port, host_header, use_tls, timeout=2.5):
    t1 = time.time()
    if use_tls:
        # The clock may still be in 1970 during boot, so certificate validity
        # checks would fail; the Date header is only used to bootstrap time.
        ctx = ssl._create_unverified_context()
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("HEAD", "/", headers={"Host": host_header,
                                           "User-Agent": "cybook-sntp/1.0",
                                           "Connection": "close"})
        resp = conn.getresponse()
        date_hdr = resp.getheader("Date")
        resp.read()
        t4 = time.time()
    finally:
        conn.close()
    if not date_hdr:
        raise ValueError("missing Date header")
    dt = email.utils.parsedate_to_datetime(date_hdr)
    if dt is None:
        raise ValueError("invalid Date header")
    if dt.tzinfo is None:
        from datetime import timezone
        dt = dt.replace(tzinfo=timezone.utc)
    target = dt.timestamp() + 0.5  # Header has 1 s resolution
    return target, t4, -1


def set_system_clock(target, now, source, stratum, quiet):
    if target < 1600000000 or target > 2500000000:
        raise ValueError("suspicious timestamp")
    diff = target - now
    if abs(diff) > 0.05:
        time.clock_settime(time.CLOCK_REALTIME, target)
    if not quiet:
        dt = time.gmtime(target)
        print("sntp-sync: %s ok stratum=%d diff=%.3fs -> %04d-%02d-%02d %02d:%02d:%02d UTC"
              % (source, stratum, diff, dt.tm_year, dt.tm_mon, dt.tm_mday,
                 dt.tm_hour, dt.tm_min, dt.tm_sec))


def main():
    quiet = "--quiet" in sys.argv
    if not hasattr(time, "clock_settime"):
        if not quiet:
            print("sntp-sync: time.clock_settime unavailable", file=sys.stderr)
        return 1
    attempts = 1 if "--once" in sys.argv else 3
    for attempt in range(attempts):
        for host in SERVERS:
            try:
                target, now, stratum = query(host)
            except Exception as e:
                if not quiet:
                    print("sntp-sync: %s failed: %s" % (host, e))
                continue
            try:
                set_system_clock(target, now, host, stratum, quiet)
                return 0
            except ValueError:
                if not quiet:
                    print("sntp-sync: %s returned a suspicious timestamp" % host)
        for host, port, host_header, use_tls in HTTP_TIME_TARGETS:
            label = "http://" + host_header if not use_tls else "https://" + host_header
            try:
                target, now, stratum = query_http(host, port, host_header, use_tls)
                set_system_clock(target, now, label, stratum, quiet)
                return 0
            except Exception as e:
                if not quiet:
                    print("sntp-sync: %s failed: %s" % (label, e))
        time.sleep(1)
    if not quiet:
        print("sntp-sync: no NTP/HTTP time server responded", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
