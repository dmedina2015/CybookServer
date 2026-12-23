#!/bin/sh
# Desligamento/reinicio seguro do Cybook (portal e linha de comando).
# Uso: /root/system-action.sh reboot|poweroff
ACTION="$1"
LOG=/root/system-action.log
echo "$(date -u '+%Y-%m-%d %H:%M:%S') system-action inicio action=$ACTION" >> "$LOG"

# 1) Encerra o AdGuard Home com SIGTERM para ele gravar stats.db/querylog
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
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') adguard encerrado (espera=${i}00ms)" >> "$LOG"
else
  echo "$(date -u '+%Y-%m-%d %H:%M:%S') adguard nao estava rodando" >> "$LOG"
fi

# 2) Para VNC/Doom se estiverem ativos (nao e' obrigatorio, mas deixa limpo)
[ -x /root/stop-gui.sh ] && /root/stop-gui.sh >/dev/null 2>&1
[ -x /root/stop-doom-web.sh ] && /root/stop-doom-web.sh >/dev/null 2>&1

# 3) Garante que tudo esta gravado no cartao SD
sync
sync
echo "$(date -u '+%Y-%m-%d %H:%M:%S') sync concluido" >> "$LOG"

case "$ACTION" in
  reboot)
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') executando reboot -f" >> "$LOG"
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
    echo "$(date -u '+%Y-%m-%d %H:%M:%S') fallback poweroff -f (AXP nao desligou?)" >> "$LOG"
    poweroff -f
    ;;
  *)
    echo "uso: $0 reboot|poweroff" >&2
    exit 2
    ;;
esac
