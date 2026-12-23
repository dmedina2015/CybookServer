#!/bin/zsh
# Sessao X11 remota GNOME-like ultralight: painel xfce4 (menu+relogio) + xfce4-terminal no XQuartz :0
# (sem WM X: usamos o quartz-wm do XQuartz, que cuida das janelas em modo rootless)
# Uso: CYBOOK_HOST=<ip> [CYBOOK_PORT=22] [CYBOOK_KEY=~/.ssh/cybook_key] ./xsession.sh
: "${CYBOOK_HOST:?defina CYBOOK_HOST com o IP ou hostname do Cybook}"
CYBOOK_PORT="${CYBOOK_PORT:-22}"
CYBOOK_KEY="${CYBOOK_KEY:-$HOME/.ssh/cybook_key}"
export DISPLAY=:0
export PATH=/opt/homebrew/bin:$PATH
exec ssh -X -o XAuthLocation=/opt/homebrew/bin/xauth -p "$CYBOOK_PORT" \
  -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes \
  -i "$CYBOOK_KEY" "root@$CYBOOK_HOST" \
  'dbus-run-session -- sh -c "xfce4-panel --disable-wm-check >/tmp/panel.log 2>&1 & sleep 2; xfce4-terminal --geometry=100x28+60+60 >/tmp/terminal.log 2>&1 & sleep 1000000"'
