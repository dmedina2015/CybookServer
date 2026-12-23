#!/bin/busybox sh
/root/stop-doom-web.sh >/dev/null 2>&1
sleep 0.3
rm -f /tmp/doom_fb /tmp/doom_in /tmp/doom-web.log /tmp/doom-http.log
cd /root/doom
nohup ./doomgeneric-web -iwad "${1:-/root/doom/freedoom1.wad}" > /tmp/doom-web.log 2>&1 &
echo $! > /tmp/doom-web.pid
sleep 1
nohup python3 /root/doom/doom-web.py > /tmp/doom-http.log 2>&1 &
echo $! > /tmp/doom-http.pid
sleep 1
ip=$(ifconfig wlan0 2>/dev/null | awk '$1=="inet" && $2 ~ /^addr:/ {sub("addr:","",$2); print $2; exit}')
if [ -z "$ip" ]; then
  echo "ERROR: wlan0 has no IP; connect Wi-Fi first"
  exit 1
fi
echo "Doom Web: http://$ip:8080  (open in a browser; click the screen to focus the keyboard)"
