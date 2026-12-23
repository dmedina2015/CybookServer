#!/usr/bin/env python3
"""Synchronize the system clock over SNTP (the Cybook has no RTC).

Usage: /root/sntp-sync.py [--quiet]
Required before starting AdGuard Home: AdGuard v1.0.x wipes the whole
stats.db if started with the clock in 1970 (deleteOldUnits underflow).
"""
import socket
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


def main():
    quiet = "--quiet" in sys.argv
    if not hasattr(time, "clock_settime"):
        print("sntp-sync: time.clock_settime unavailable", file=sys.stderr)
        return 1
    for attempt in range(3):
        for host in SERVERS:
            try:
                target, now, stratum = query(host)
            except Exception as e:
                if not quiet:
                    print("sntp-sync: %s failed: %s" % (host, e))
                continue
            if target < 1600000000 or target > 2500000000:
                if not quiet:
                    print("sntp-sync: %s returned a suspicious timestamp" % host)
                continue
            diff = target - now
            if abs(diff) > 0.05:
                time.clock_settime(time.CLOCK_REALTIME, target)
            dt = time.gmtime(target)
            if not quiet:
                print("sntp-sync: %s ok stratum=%d diff=%.3fs -> %04d-%02d-%02d %02d:%02d:%02d UTC"
                      % (host, stratum, diff, dt.tm_year, dt.tm_mon, dt.tm_mday,
                         dt.tm_hour, dt.tm_min, dt.tm_sec))
            return 0
        time.sleep(1)
    print("sntp-sync: no NTP server responded", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
