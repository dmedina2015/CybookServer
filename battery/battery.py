#!/usr/bin/env python3
"""Le a bateria do Cybook Muse via AXP209 (/dev/i2c-0, addr 0x34)."""
import fcntl
import json
import os
import sys

I2C_SLAVE = 0x0703
AXP_ADDR = 0x34
BUS = 0

_fd = None
_lock = None

def _open():
    global _fd, _lock
    if _fd is None:
        import threading
        _lock = threading.Lock()
        _fd = os.open("/dev/i2c-%d" % BUS, os.O_RDWR)
        fcntl.ioctl(_fd, I2C_SLAVE, AXP_ADDR)

def read_regs(reg, n=1):
    _open()
    with _lock:
        os.write(_fd, bytes([reg & 0xFF]))
        data = os.read(_fd, n)
        return list(data)

def read_battery():
    regs = {
        "st0": read_regs(0x00)[0],
        "st1": read_regs(0x01)[0],
        "v_h": read_regs(0x78)[0],
        "v_l": read_regs(0x79)[0],
        "ci_h": read_regs(0x7A)[0],
        "ci_l": read_regs(0x7B)[0],
        "di_h": read_regs(0x7C)[0],
        "di_l": read_regs(0x7D)[0],
        "fg": read_regs(0xB9)[0],
        "chip": read_regs(0x03)[0],
    }
    st0 = regs["st0"]; st1 = regs["st1"]
    present = bool(st1 & 0x20)
    dead = bool(st1 & 0x08)
    charging = bool(st0 & 0x04)
    vbus = bool(st0 & 0x20)
    acin = bool(st0 & 0x80)
    v_raw = (regs["v_h"] << 4) | regs["v_l"]
    ci_raw = (regs["ci_h"] << 4) | regs["ci_l"]
    di_raw = (regs["di_h"] << 5) | regs["di_l"]
    voltage_mv = round(v_raw * 1.1)
    charge_ma = round(ci_raw * 0.5, 1)
    discharge_ma = round(di_raw * 0.5, 1)
    capacity = regs["fg"] & 0x7F
    if capacity > 100:
        capacity = 100
    if not present:
        status = "absent"
    elif charging:
        status = "charging"
    elif discharge_ma > 0:
        status = "discharging"
    elif capacity >= 100:
        status = "full"
    else:
        status = "not_charging"
    return {
        "present": present,
        "health": "dead" if dead else "good",
        "status": status,
        "charging": charging,
        "vbus": vbus,
        "acin": acin,
        "capacity": capacity,
        "voltage_mv": voltage_mv,
        "charge_current_ma": charge_ma,
        "discharge_current_ma": discharge_ma,
        "chip_id": "0x%02x" % regs["chip"],
        "raw": regs,
    }

def main():
    b = read_battery()
    if "--json" in sys.argv:
        print(json.dumps(b, indent=2))
        return
    st = {
        "charging": "CARREGANDO",
        "discharging": "DESCARREGANDO",
        "full": "CHEIA",
        "not_charging": "NAO CARREGANDO",
        "absent": "SEM BATERIA",
    }.get(b["status"], b["status"])
    if b["charging"] and b["charge_current_ma"] > 0:
        cur = "+%.1f mA (carga)" % b["charge_current_ma"]
    elif b["discharge_current_ma"] > 0:
        cur = "-%.1f mA (descarga)" % b["discharge_current_ma"]
    else:
        cur = "0 mA"
    print("Bateria: %d%% | %s | %.2f V | %s | saude=%s | USB=%s" % (
        b["capacity"], st, b["voltage_mv"] / 1000.0, cur,
        "boa" if b["health"] == "good" else "RUIM",
        "sim" if b["vbus"] else "nao"))

if __name__ == "__main__":
    main()
