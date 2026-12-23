#!/bin/busybox sh
export PATH=/sbin:/usr/sbin:/bin:/usr/bin
export HOME=/root
export XDG_CONFIG_HOME=/root/.config
export XDG_CACHE_HOME=/root/.cache
if ! mkdir /tmp/gui.lock 2>/dev/null; then
  echo "GUI is already running (/tmp/gui.lock)"
  exit 0
fi
if [ -S /tmp/.X11-unix/X1 ]; then
  echo "Xvfb :1 is already running"
  exit 0
fi
if [ ! -f /root/.vnc/passwd ]; then
  if [ -n "$CYBOOK_VNC_PASS" ]; then
    mkdir -p /root/.vnc
    x11vnc -storepasswd "$CYBOOK_VNC_PASS" /root/.vnc/passwd >/dev/null 2>&1
  else
    echo "ERROR: /root/.vnc/passwd does not exist; set CYBOOK_VNC_PASS or run: x11vnc -storepasswd <password> /root/.vnc/passwd"
    rm -rf /tmp/gui.lock
    exit 1
  fi
fi
Xvfb :1 -screen 0 1024x768x24 -nolisten tcp -dpi 96 >/tmp/xvfb.log 2>&1 &
XPID=$!
i=0
while [ ! -S /tmp/.X11-unix/X1 ] && [ $i -lt 40 ]; do
  sleep 0.25
  i=$((i+1))
done
if [ ! -S /tmp/.X11-unix/X1 ]; then
  echo "ERROR: Xvfb did not start"
  cat /tmp/xvfb.log
  rm -rf /tmp/gui.lock
  exit 1
fi
# x11vnc with supervisor: restart after 2 s if it crashes
(
  while true; do
    x11vnc -display :1 -forever -shared -noshm -rfbauth /root/.vnc/passwd -rfbport 5900 -noxdamage -o /tmp/x11vnc.log >/dev/null 2>&1
    sleep 2
  done
) &
VPID=$!
DISPLAY=:1 HOME=/root NO_AT_BRIDGE=1 XDG_CONFIG_HOME=/root/.config dbus-run-session -- /root/gui-session.sh >/tmp/gui-session.log 2>&1 &
SPID=$!
echo "$XPID $VPID $SPID" > /tmp/gui.pids
echo "XFCE VNC desktop started: Xvfb :1 (1024x768), VNC :5900"
