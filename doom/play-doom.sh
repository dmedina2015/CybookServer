#!/bin/busybox sh
if ! netstat -tln 2>/dev/null | grep -q ':5900 '; then
  /root/start-gui.sh
  sleep 2
fi
if pidof doomgeneric >/dev/null 2>&1; then
  echo "Doom ja esta rodando no VNC :5900"
else
  cd /root/doom
  WAD="${1:-/root/doom/freedoom1.wad}"
  DISPLAY=:1 nohup ./doomgeneric -iwad "$WAD" >/tmp/doom.log 2>&1 &
  sleep 1
  echo "Doom iniciado (WAD=$WAD). Abra no cliente VNC em <ip-do-cybook>:5900 (senha configurada em /root/.vnc/passwd)"
fi
