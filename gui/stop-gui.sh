#!/bin/busybox sh
if [ -f /tmp/gui.pids ]; then
  for p in $(cat /tmp/gui.pids); do kill $p 2>/dev/null; done
fi
for p in /proc/[0-9]*; do
  c=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
  case "$c" in
    *"/root/gui-session.sh"*) kill "${p#/proc/}" 2>/dev/null ;;
  esac
done
for p in xfsettingsd xfwm4 xfce4-panel xfdesktop Thunar thunar xfce4-terminal xfce4-taskmanager xfce4-appfinder xfce4-notifyd xfce4-clipman xfconfd xarchiver xfce4-screenshooter mousepad galculator x11vnc Xvfb dbus-run-session icewm lxterminal pcmanfm xterm openbox feh; do
  killall "$p" 2>/dev/null
done
sleep 0.7
for p in $(cat /tmp/gui.pids 2>/dev/null); do kill -9 $p 2>/dev/null; done
for p in xfsettingsd xfwm4 xfce4-panel xfdesktop Thunar thunar xfce4-terminal xfce4-taskmanager xfce4-appfinder xfconfd xarchiver mousepad galculator x11vnc Xvfb openbox; do
  killall -9 "$p" 2>/dev/null
done
rm -rf /tmp/gui.lock /tmp/gui.pids
echo "XFCE desktop stopped"
