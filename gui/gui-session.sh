#!/bin/busybox sh
export PATH=/sbin:/usr/sbin:/bin:/usr/bin
export HOME=/root
export DISPLAY=:1
export NO_AT_BRIDGE=1
export XDG_CONFIG_HOME=/root/.config
export XDG_CACHE_HOME=/root/.cache
export XDG_DATA_HOME=/root/.local/share
export LANG=pt_BR.UTF-8
export LANGUAGE=pt_BR:pt:en

# Protect essential services: if memory runs short, the OOM killer takes the desktop first
for p in /proc/[0-9]*; do
  c=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
  case "$c" in
    *wpa_supplicant*|*dropbear*|*AdGuardHome*|*tailscaled*|*battery-web.py*|*health-monitor.py*)
      echo -600 > "$p/oom_score_adj" 2>/dev/null
      ;;
  esac
done

# Start the lightweight desktop: xfwm4 + panel + xfsettingsd; wallpaper via feh
# (no xfdesktop to save RAM). Children inherit oom_score_adj=500.
sh -c 'echo 500 > /proc/self/oom_score_adj 2>/dev/null; exec xfsettingsd' >/tmp/xfsettingsd.log 2>&1 &
sleep 0.5
sh -c 'echo 500 > /proc/self/oom_score_adj 2>/dev/null; exec xfwm4' >/tmp/xfwm4.log 2>&1 &
sleep 0.5
sh -c 'echo 500 > /proc/self/oom_score_adj 2>/dev/null; exec xfce4-panel' >/tmp/xfce4-panel.log 2>&1 &
sleep 0.5
if [ -f /root/.config/cybook/wallpaper.png ]; then
  feh --no-fehbg --bg-fill /root/.config/cybook/wallpaper.png >/tmp/feh.log 2>&1
fi

while true; do sleep 3600; done
