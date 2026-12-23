#!/bin/busybox sh
if ! netstat -tln 2>/dev/null | grep -q ':5900 '; then
  /root/start-gui.sh
  sleep 2
fi
if pidof doomgeneric >/dev/null 2>&1; then
  echo "Doom is already running on VNC :5900"
else
  cd /root/doom
  WAD="${1:-/root/doom/freedoom1.wad}"
  DISPLAY=:1 nohup ./doomgeneric -iwad "$WAD" >/tmp/doom.log 2>&1 &
  sleep 1
  echo "Doom started (WAD=$WAD). Open a VNC client at <cybook-ip>:5900 (password configured in /root/.vnc/passwd)"
fi
