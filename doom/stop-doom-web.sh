#!/bin/busybox sh
for f in /tmp/doom-web.pid /tmp/doom-http.pid; do
  [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null
  rm -f "$f"
done
killall -q doomgeneric-web 2>/dev/null
echo "Doom Web stopped"
