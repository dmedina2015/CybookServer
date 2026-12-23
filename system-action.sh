#!/bin/sh
# Safe shutdown/reboot for the Cybook (portal and command line).
# Usage: /root/system-action.sh reboot|poweroff
ACTION="$1"
LOG=/root/system-action.log
echo "$(date -u '+%Y-%m-%d %H:%M:%S') system-action start action=$ACTION" >> "$LOG"

# 1) Stop AdGuard Home with SIGTERM so it flushes stats.db/querylog
ADG_PID=$(cat /tmp/adguard.pid 2>/dev/null)
if [ -n "$ADG_PID" ] && [ -d "/proc/$ADG_PID" ] && grep -qa AdGuardHome "/proc/$ADG_PID/cmdline" 2>/dev/null; then
  kill -TERM "$ADG_PID" 2>/dev/null
  i=0
  while [ $i -lt 80 ]; do
    [ -d "/proc/$ADG_PID" ] || break
    st=$(awk '{print $3}' "/proc/$ADG_PID/stat" 2>/dev/null)
    [ "$st" = "Z" ] && break
    sleep 0.1
    i=$((i+1))
  done
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') adguard stopped (wait=${i}00ms)" >> "$LOG"
else
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') adguard was not running" >> "$LOG"
fi

# 2) Stop VNC/Doom if running (optional, but leaves a clean state)
[ -x /root/stop-gui.sh ] && /root/stop-gui.sh >/dev/null 2>&1
[ -x /root/stop-doom-web.sh ] && /root/stop-doom-web.sh >/dev/null 2>&1

# 3) Make sure everything is flushed to the SD card
sync
sync
echo "$(date -u '+%Y-%m-%d %H:%M:%S') sync complete" >> "$LOG"

case "$ACTION" in
  reboot)
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') executing reboot -f" >> "$LOG"
    reboot -f
    ;;
  poweroff|shutdown)
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') poweroff AXP209 reg 0x32=0x80" >> "$LOG"
    python3 - <<'PYEOF'
import fcntl
import os
import time
fd = os.open("/dev/i2c-0", os.O_RDWR)
try:
    fcntl.ioctl(fd, 0x0703, 0x34)  # I2C_SLAVE 0x34 (AXP209)
    os.write(fd, bytes([0x32, 0x80]))  # AXP20X_OFF_CTRL: bit7 = power off
    time.sleep(0.5)
finally:
    os.close(fd)
PYEOF
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') fallback poweroff -f (AXP did not power off?)" >> "$LOG"
    poweroff -f
    ;;
  *)
    echo "usage: $0 reboot|poweroff" >&2
    exit 2
    ;;
esac
