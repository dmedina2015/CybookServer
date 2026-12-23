#!/bin/sh
# Interactive first-boot setup for a freshly flashed Cybook image.
# Run as root over the USB serial console (ttyGS0) or SSH:
#   /root/cybook-setup.sh
# Writes network/Wi-Fi config, optional SSH key, root password, VNC password and
# WebDAV digest credentials. Takes effect after: reboot

PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

if [ "$(id -u)" != "0" ]; then
  echo "Run as root."
  exit 1
fi

ask() {
  # ask <prompt> <default>
  printf "%s [%s]: " "$1" "$2"
  read -r ans
  if [ -n "$ans" ]; then printf "%s" "$ans"; else printf "%s" "$2"; fi
}

echo "============================================================"
echo " Cybook Muse / Saraiva Lev - first-boot setup"
echo "============================================================"

HOSTNAME="$(ask 'Hostname' cybook)"
IP="$(ask 'Static IP address' 192.168.1.50)"
NETMASK="$(ask 'Netmask' 255.255.255.0)"
GW="$(ask 'Gateway' 192.168.1.1)"
NOTIFY="$(ask 'Notify host (optional, empty to disable)' '')"

cat > /etc/cybook.conf <<EOF
CYBOOK_HOSTNAME=$HOSTNAME
CYBOOK_IP=$IP
CYBOOK_NETMASK=$NETMASK
CYBOOK_GW=$GW
CYBOOK_NOTIFY_HOST=$NOTIFY
EOF
chmod 644 /etc/cybook.conf
echo "Saved /etc/cybook.conf"

echo
echo "--- Wi-Fi (2.4 GHz only) ---"
printf "SSID (empty to skip): "
read -r SSID
if [ -n "$SSID" ]; then
  printf "Wi-Fi password: "
  stty -echo 2>/dev/null || true
  read -r WPASS
  stty echo 2>/dev/null || true
  echo
  if [ -n "$WPASS" ]; then
    if command -v wpa_passphrase >/dev/null 2>&1; then
      {
        echo "ctrl_interface=/var/run/wpa_supplicant"
        wpa_passphrase "$SSID" "$WPASS" | sed '/^[[:space:]]*#/d'
      } > /etc/wpa_supplicant.conf
      chmod 600 /etc/wpa_supplicant.conf
      echo "Saved /etc/wpa_supplicant.conf"
    else
      echo "wpa_passphrase not found; skipping Wi-Fi config"
    fi
  fi
fi

echo
echo "--- SSH authorized key ---"
printf "Paste SSH public key (empty to skip): "
read -r PUBKEY
if [ -n "$PUBKEY" ]; then
  mkdir -p /root/.ssh
  chmod 700 /root/.ssh
  printf '%s\n' "$PUBKEY" > /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
  echo "Saved /root/.ssh/authorized_keys"
fi

echo
echo "--- Root password ---"
printf "Change root password now? [y/N]: "
read -r CH
case "$CH" in
  y|Y) passwd root ;;
esac

echo
echo "--- VNC password (optional) ---"
if command -v x11vnc >/dev/null 2>&1; then
  printf "VNC password (empty to skip): "
  stty -echo 2>/dev/null || true
  read -r VPASS
  stty echo 2>/dev/null || true
  echo
  if [ -n "$VPASS" ]; then
    mkdir -p /root/.vnc
    x11vnc -storepasswd "$VPASS" /root/.vnc/passwd >/dev/null 2>&1
    chmod 600 /root/.vnc/passwd
    echo "Saved /root/.vnc/passwd"
  fi
else
  echo "x11vnc not installed; skipping."
fi

echo
echo "--- WebDAV password (user 'share') ---"
printf "WebDAV password (empty to skip): "
stty -echo 2>/dev/null || true
read -r WEBPASS
stty echo 2>/dev/null || true
echo
if [ -n "$WEBPASS" ]; then
  python3 - "$WEBPASS" > /etc/lighttpd/webdav.htdigest <<'PY'
import hashlib, sys
p = sys.argv[1]
u, r = "share", "Cybook Share"
print("%s:%s:%s" % (u, r, hashlib.md5(("%s:%s:%s" % (u, r, p)).encode()).hexdigest()))
PY
  chown 0:lighttpd /etc/lighttpd/webdav.htdigest 2>/dev/null || true
  chmod 640 /etc/lighttpd/webdav.htdigest
  echo "Saved /etc/lighttpd/webdav.htdigest"
fi

sync
echo
echo "Setup complete. Reboot to apply the network settings:"
echo "  reboot"
echo
echo "After reboot:"
echo "  Portal:   http://$IP:8082"
echo "  SSH:      ssh root@$IP"
echo "  Optional: configure AdGuard Home on http://$IP:3000"
echo "            and Tailscale with: tailscale up"
