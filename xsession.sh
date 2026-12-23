#!/bin/zsh
# Ultralight GNOME-like remote X11 session: xfce4 panel (menu+clock) + xfce4-terminal in XQuartz :0
# (no X WM: we use XQuartz quartz-wm, which handles windows in rootless mode)
# Usage: CYBOOK_HOST=<ip> [CYBOOK_PORT=22] [CYBOOK_KEY=~/.ssh/cybook_key] ./xsession.sh
: "${CYBOOK_HOST:?set CYBOOK_HOST to the Cybook IP or hostname}"
CYBOOK_PORT="${CYBOOK_PORT:-22}"
CYBOOK_KEY="${CYBOOK_KEY:-$HOME/.ssh/cybook_key}"
export DISPLAY=:0
export PATH=/opt/homebrew/bin:$PATH
exec ssh -X -o XAuthLocation=/opt/homebrew/bin/xauth -p "$CYBOOK_PORT" \
  -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes \
  -i "$CYBOOK_KEY" "root@$CYBOOK_HOST" \
  'dbus-run-session -- sh -c "xfce4-panel --disable-wm-check >/tmp/panel.log 2>&1 & sleep 2; xfce4-terminal --geometry=100x28+60+60 >/tmp/terminal.log 2>&1 & sleep 1000000"'
