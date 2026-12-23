#!/usr/bin/env bash
# Build a ready-to-flash microSD card image for the Cybook Muse / Saraiva Lev.
#
# The resulting raw image has an MBR, a 1 MiB offset ext4 rootfs and U-Boot at the 8 KiB
# raw offset. Kernel, DTB and U-Boot are built from source unless --boot-dir is given.
#
# Usage:
#   sudo -E scripts/build-image.sh [OPTIONS]
#
# Options:
#   --output PATH          Output raw image (default: out/cybook-lev-sdcard.img)
#   --boot-dir DIR         Directory with prebuilt zImage, DTB and u-boot-sdboot.bin
#   --image-size-mb N      Raw image size in MiB (default: 3072)
#   --minimal              Install only core packages (no XFCE/VNC/Doom build tools)
#   --no-adguard           Do not download/include the AdGuard Home binary
#   --rebuild-boot         Rebuild kernel/DTB/U-Boot even if build/boot already has them
#   --xz                   Also write <output>.xz
#   -h, --help             Show this help
#
# Optional personalisation (baked into the image; all optional):
#   CYBOOK_HOSTNAME        default: cybook
#   CYBOOK_IP              default: 192.168.1.50
#   CYBOOK_NETMASK         default: 255.255.255.0
#   CYBOOK_GW              default: 192.168.1.1
#   CYBOOK_NOTIFY_HOST     default: empty
#   WIFI_SSID, WIFI_PASS   creates /etc/wpa_supplicant.conf (2.4 GHz only)
#   SSH_PUBKEY or SSH_PUBKEY_FILE
#   ROOT_PASSWORD          sets the root password
#   VNC_PASS               creates /root/.vnc/passwd (full variant)
#   WEBDAV_USER            default: share
#   WEBDAV_PASS            creates /etc/lighttpd/webdav.htdigest
#
# The image itself contains no personal data by default. On first boot, connect the
# USB serial console and run /root/cybook-setup.sh to configure network, SSH, etc.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT="$ROOT_DIR/out/cybook-lev-sdcard.img"
BOOT_DIR=""
IMAGE_SIZE_MB="${IMAGE_SIZE_MB:-3072}"
VARIANT="${CYBOOK_IMAGE_VARIANT:-full}"
INCLUDE_ADGUARD=1
REBUILD_BOOT=0
MAKE_XZ=0

usage() { sed -n '2,37p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --output) OUTPUT="$2"; shift 2 ;;
    --boot-dir) BOOT_DIR="$2"; shift 2 ;;
    --image-size-mb) IMAGE_SIZE_MB="$2"; shift 2 ;;
    --minimal) VARIANT="minimal"; shift ;;
    --no-adguard) INCLUDE_ADGUARD=0; shift ;;
    --rebuild-boot) REBUILD_BOOT=1; shift ;;
    --xz) MAKE_XZ=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

log() { printf '[build-image] %s\n' "$*"; }
die() { printf '[build-image] ERROR: %s\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  log "root privileges are required (chroot, mkfs). Re-running with sudo -E ..."
  exec sudo -E bash "$0" "$@"
fi

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing command '$1'. Install image-build dependencies first (see README 'Building the SD card image')."
}

for c in curl tar xz sha256sum sfdisk mkfs.ext4 e2fsck mkswap chroot qemu-arm-static python3; do
  need_cmd "$c"
done

# Check ARM binfmt so chroot can exec apk/dropbearkey/etc.
if [ ! -e /proc/sys/fs/binfmt_misc/qemu-arm ]; then
  log "warning: /proc/sys/fs/binfmt_misc/qemu-arm not found; trying to enable it"
  if command -v update-binfmts >/dev/null 2>&1; then
    update-binfmts --enable qemu-arm >/dev/null 2>&1 || true
  fi
  [ -e /proc/sys/fs/binfmt_misc/qemu-arm ] || die "ARM binfmt not enabled. Install qemu-user-static + binfmt-support and run: sudo update-binfmts --enable qemu-arm"
fi

CACHE_DIR="${CYBOOK_CACHE_DIR:-$ROOT_DIR/build/cache}"
WORK_DIR="${CYBOOK_WORK_DIR:-$ROOT_DIR/build/work-image}"
ROOTFS="$WORK_DIR/rootfs"
BOOT_OUT="${BOOT_DIR:-$ROOT_DIR/build/boot}"

mkdir -p "$CACHE_DIR" "$(dirname "$OUTPUT")"

download() {
  local url="$1" dest="$2"
  if [ -s "$dest" ]; then
    log "using cached $(basename "$dest")"
    return
  fi
  log "downloading $url"
  local tmp="${dest}.part"
  curl -fL --retry 3 --connect-timeout 20 -o "$tmp" "$url"
  mv "$tmp" "$dest"
}

# ---------------- Boot artifacts ----------------
if [ -n "$BOOT_DIR" ]; then
  for f in zImage sun5i-a13-cybook-muse.dtb u-boot-sdboot.bin; do
    [ -s "$BOOT_DIR/$f" ] || die "--boot-dir is missing $f"
  done
  log "using prebuilt boot artifacts from $BOOT_DIR"
else
  if [ "$REBUILD_BOOT" = 1 ]; then
    rm -f "$BOOT_OUT/zImage" "$BOOT_OUT/sun5i-a13-cybook-muse.dtb" "$BOOT_OUT/u-boot-sdboot.bin"
  fi
  if [ ! -s "$BOOT_OUT/zImage" ] || [ ! -s "$BOOT_OUT/sun5i-a13-cybook-muse.dtb" ] || [ ! -s "$BOOT_OUT/u-boot-sdboot.bin" ]; then
    log "building kernel, DTB and U-Boot from source (first run takes several minutes)"
    bash "$ROOT_DIR/scripts/build-boot.sh" --output "$BOOT_OUT" --cache "$CACHE_DIR"
  else
    log "reusing boot artifacts in $BOOT_OUT"
  fi
  BOOT_DIR="$BOOT_OUT"
fi

# ---------------- Rootfs ----------------
ALPINE_VER="3.20.9"
ALPINE_FILE="alpine-minirootfs-${ALPINE_VER}-armv7.tar.gz"
ALPINE_URL="https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/${ALPINE_FILE}"
ALPINE_SHA256="717bb0fab85b7db95e0b856bd3582db2e7acfef963843c1d5d623153e265a122"
ALPINE_TAR="$CACHE_DIR/$ALPINE_FILE"
download "$ALPINE_URL" "$ALPINE_TAR"
( cd "$CACHE_DIR" && printf '%s  %s\n' "$ALPINE_SHA256" "$ALPINE_FILE" | sha256sum -c - >/dev/null ) || die "Alpine minirootfs checksum mismatch"

log "preparing rootfs"
rm -rf "$ROOTFS"
mkdir -p "$ROOTFS"
tar -xzf "$ALPINE_TAR" -C "$ROOTFS"
install -m 755 /usr/bin/qemu-arm-static "$ROOTFS/usr/bin/qemu-arm-static"
cp /etc/resolv.conf "$ROOTFS/etc/resolv.conf"

# Boot files and init
install -d "$ROOTFS/boot"
install -m 644 "$BOOT_DIR/zImage" "$ROOTFS/boot/zImage"
install -m 644 "$BOOT_DIR/sun5i-a13-cybook-muse.dtb" "$ROOTFS/boot/sun5i-a13-cybook-muse.dtb"
install -m 644 "$BOOT_DIR/u-boot-sdboot.bin" "$ROOTFS/boot/u-boot-sdboot.bin"
install -m 755 "$ROOT_DIR/sdroot/init" "$ROOTFS/init"

# System scripts and configs
install -d "$ROOTFS/root/doom" "$ROOTFS/root/.config/xfce4/xfconf/xfce-perchannel-xml" \
           "$ROOTFS/root/.config/xfce4/terminal" "$ROOTFS/root/.config/cybook"
for f in battery/battery.py battery/battery-web.py health-monitor.py sntp-sync.py system-action.sh \
         gui/start-gui.sh gui/gui-session.sh gui/stop-gui.sh \
         doom/play-doom.sh doom/stop-doom.sh doom/play-doom-web.sh doom/stop-doom-web.sh; do
  install -m 755 "$ROOT_DIR/$f" "$ROOTFS/root/$(basename "$f")"
done
install -m 755 "$ROOT_DIR/doom/web/doom-web.py" "$ROOTFS/root/doom/doom-web.py"
install -m 755 "$ROOT_DIR/scripts/cybook-setup.sh" "$ROOTFS/root/cybook-setup.sh"
ln -sf /root/cybook-setup.sh "$ROOTFS/usr/bin/cybook-setup"
install -d "$ROOTFS/etc/lighttpd"
install -m 644 "$ROOT_DIR/gui/xfce/xfce4-panel.xml" "$ROOTFS/root/.config/xfce4/xfconf/xfce-perchannel-xml/"
install -m 644 "$ROOT_DIR/gui/xfce/xfwm4.xml" "$ROOTFS/root/.config/xfce4/xfconf/xfce-perchannel-xml/"
install -m 644 "$ROOT_DIR/gui/xfce/xsettings.xml" "$ROOTFS/root/.config/xfce4/xfconf/xfce-perchannel-xml/"
install -m 644 "$ROOT_DIR/gui/xfce/terminalrc" "$ROOTFS/root/.config/xfce4/terminal/terminalrc"
install -m 644 "$ROOT_DIR/motd" "$ROOTFS/etc/motd"
install -m 644 "$ROOT_DIR/configs/webdav.conf" "$ROOTFS/etc/lighttpd/webdav.conf"

# Packages
CORE_PKGS="ca-certificates python3 dropbear wpa_supplicant iw lighttpd lighttpd-mod_auth lighttpd-mod_webdav openssh-sftp-server rsync tailscale i2c-tools htop nano"
FULL_PKGS="xvfb x11vnc xterm xfce4-session xfwm4 xfce4-panel xfce4-settings thunar xfce4-terminal xfce4-appfinder xfce4-taskmanager xfce4-screenshooter xfce4-notifyd xfce4-clipman-plugin xarchiver feh scrot numix-themes greybird-themes dbus dbus-x11 font-dejavu font-misc-misc gsettings-desktop-schemas adwaita-icon-theme hicolor-icon-theme galculator mousepad build-base libx11-dev xwd xwininfo"
PKGS="$CORE_PKGS"
if [ "$VARIANT" = "full" ]; then
  PKGS="$CORE_PKGS $FULL_PKGS"
fi

CHROOT_MOUNTED=0
mount_chroot() {
  mount --bind /dev "$ROOTFS/dev"
  mount -t proc proc "$ROOTFS/proc"
  mount -t sysfs sysfs "$ROOTFS/sys"
  CHROOT_MOUNTED=1
}
umount_chroot() {
  if [ "$CHROOT_MOUNTED" = 1 ]; then
    umount "$ROOTFS/dev" "$ROOTFS/proc" "$ROOTFS/sys" 2>/dev/null || true
    CHROOT_MOUNTED=0
  fi
}
trap umount_chroot EXIT

log "installing Alpine packages ($VARIANT variant)"
mount_chroot
chroot "$ROOTFS" /usr/bin/qemu-arm-static /bin/sh -c "
  set -e
  export PATH=/usr/sbin:/usr/bin:/sbin:/bin
  apk update
  apk add --no-cache $PKGS
  rm -rf /var/cache/apk/* /tmp/* /var/tmp/*
"

# SSH host key, root password, VNC password (inside chroot while qemu is present)
log "generating SSH host key and credentials"
mkdir -p "$ROOTFS/root/.ssh" "$ROOTFS/etc/dropbear" "$ROOTFS/root/.vnc"
chmod 700 "$ROOTFS/root" "$ROOTFS/root/.ssh"
chmod 755 "$ROOTFS/etc/dropbear"
chroot "$ROOTFS" /usr/bin/qemu-arm-static /bin/sh -c '
  set -e
  export PATH=/usr/sbin:/usr/bin:/sbin:/bin
  dropbearkey -t ed25519 -f /etc/dropbear/dropbear_ed25519_host_key >/dev/null
  chmod 600 /etc/dropbear/dropbear_ed25519_host_key
'
if [ -n "${ROOT_PASSWORD:-}" ]; then
  log "setting root password"
  env ROOT_PASSWORD="$ROOT_PASSWORD" chroot "$ROOTFS" /usr/bin/qemu-arm-static /bin/sh -c \
    'printf "root:%s\n" "$ROOT_PASSWORD" | chpasswd'
fi
if [ -n "${VNC_PASS:-}" ] && [ "$VARIANT" = "full" ]; then
  log "storing VNC password"
  env VNC_PASS="$VNC_PASS" chroot "$ROOTFS" /usr/bin/qemu-arm-static /bin/sh -c '
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    mkdir -p /root/.vnc
    x11vnc -storepasswd "$VNC_PASS" /root/.vnc/passwd >/dev/null 2>&1
    chmod 600 /root/.vnc/passwd
  '
fi

umount_chroot
rm -f "$ROOTFS/usr/bin/qemu-arm-static"
printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "$ROOTFS/etc/resolv.conf"

# Network config
cat > "$ROOTFS/etc/cybook.conf" <<EOF
CYBOOK_HOSTNAME=${CYBOOK_HOSTNAME:-cybook}
CYBOOK_IP=${CYBOOK_IP:-192.168.1.50}
CYBOOK_NETMASK=${CYBOOK_NETMASK:-255.255.255.0}
CYBOOK_GW=${CYBOOK_GW:-192.168.1.1}
CYBOOK_NOTIFY_HOST=${CYBOOK_NOTIFY_HOST:-}
EOF
chmod 644 "$ROOTFS/etc/cybook.conf"

# Optional Wi-Fi config
if [ -n "${WIFI_SSID:-}" ] && [ -n "${WIFI_PASS:-}" ]; then
  log "writing Wi-Fi configuration"
  python3 - "$WIFI_SSID" "$WIFI_PASS" > "$ROOTFS/etc/wpa_supplicant.conf" <<'PY'
import hashlib, sys
ssid, pw = sys.argv[1], sys.argv[2]
psk = hashlib.pbkdf2_hmac("sha1", pw.encode(), ssid.encode(), 4096, 32).hex()
def esc(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')
print("ctrl_interface=/var/run/wpa_supplicant")
print("network={")
print('\tssid="%s"' % esc(ssid))
print("\tpsk=%s" % psk)
print("}")
PY
  chmod 600 "$ROOTFS/etc/wpa_supplicant.conf"
fi

# Optional SSH public key
if [ -n "${SSH_PUBKEY_FILE:-}" ]; then
  [ -s "$SSH_PUBKEY_FILE" ] || die "SSH_PUBKEY_FILE not found: $SSH_PUBKEY_FILE"
  install -m 600 "$SSH_PUBKEY_FILE" "$ROOTFS/root/.ssh/authorized_keys"
elif [ -n "${SSH_PUBKEY:-}" ]; then
  printf '%s\n' "$SSH_PUBKEY" > "$ROOTFS/root/.ssh/authorized_keys"
  chmod 600 "$ROOTFS/root/.ssh/authorized_keys"
fi

# WebDAV folder + optional digest password
install -d -m 2775 "$ROOTFS/srv/share"
LT_UID="$(awk -F: '$1=="lighttpd"{print $3}' "$ROOTFS/etc/passwd" | head -1)"
LT_GID="$(awk -F: '$1=="lighttpd"{print $3}' "$ROOTFS/etc/group" | head -1)"
if [ -n "$LT_UID" ] && [ -n "$LT_GID" ]; then
  chown "$LT_UID:$LT_GID" "$ROOTFS/srv/share"
  chmod 2775 "$ROOTFS/srv/share"
fi
WEBDAV_USER="${WEBDAV_USER:-share}"
if [ -n "${WEBDAV_PASS:-}" ]; then
  log "writing WebDAV digest credentials"
  python3 - "$WEBDAV_USER" "$WEBDAV_PASS" > "$ROOTFS/etc/lighttpd/webdav.htdigest" <<'PY'
import hashlib, sys
u, p = sys.argv[1], sys.argv[2]
r = "Cybook Share"
print("%s:%s:%s" % (u, r, hashlib.md5(("%s:%s:%s" % (u, r, p)).encode()).hexdigest()))
PY
  if [ -n "$LT_GID" ]; then chown "0:$LT_GID" "$ROOTFS/etc/lighttpd/webdav.htdigest"; fi
  chmod 640 "$ROOTFS/etc/lighttpd/webdav.htdigest"
fi

# Optional AdGuard Home binary (no config: configure on first use)
if [ "$INCLUDE_ADGUARD" = 1 ]; then
  AGH_TAR="$CACHE_DIR/AdGuardHome_linux_armv7-v1.0.2.tar.gz"
  download "https://github.com/AdguardTeam/AdGuardHome/releases/download/v1.0.2/AdGuardHome_linux_armv7.tar.gz" "$AGH_TAR"
  log "installing AdGuard Home binary"
  rm -rf "$WORK_DIR/agh"
  mkdir -p "$WORK_DIR/agh" "$ROOTFS/opt/AdGuardHome"
  tar -xzf "$AGH_TAR" -C "$WORK_DIR/agh"
  install -m 700 "$WORK_DIR/agh/AdGuardHome/AdGuardHome" "$ROOTFS/opt/AdGuardHome/AdGuardHome"
  chmod 700 "$ROOTFS/opt/AdGuardHome"
fi

# 512 MB swap file (required by AdGuard with large filter lists)
log "creating 512 MB swap file"
rm -f "$ROOTFS/swapfile"
truncate -s 512M "$ROOTFS/swapfile"
chmod 600 "$ROOTFS/swapfile"
mkswap -L swap "$ROOTFS/swapfile" >/dev/null

# ---------------- Assemble image ----------------
USED_MB="$(du -sm "$ROOTFS" | awk '{print $1}')"
PART_MB=$((IMAGE_SIZE_MB - 1))
if [ "$PART_MB" -lt $((USED_MB + 256)) ]; then
  die "image too small: rootfs needs ~${USED_MB} MiB + free space, partition is ${PART_MB} MiB. Use --image-size-mb $((USED_MB + 512 + 1))."
fi

ROOTFS_IMG="$WORK_DIR/rootfs.ext4"
rm -f "$ROOTFS_IMG"
truncate -s "${PART_MB}M" "$ROOTFS_IMG"
log "creating ext4 filesystem (used ${USED_MB} MiB in ${PART_MB} MiB partition)"
if ! mkfs.ext4 -q -F -L rootfs -O '^metadata_csum,^64bit,^orphan_file' -d "$ROOTFS" "$ROOTFS_IMG" 2>/dev/null; then
  rm -f "$ROOTFS_IMG"
  truncate -s "${PART_MB}M" "$ROOTFS_IMG"
  mkfs.ext4 -q -F -L rootfs -O '^metadata_csum,^64bit' -d "$ROOTFS" "$ROOTFS_IMG"
fi
e2fsck -fn "$ROOTFS_IMG" >/dev/null

log "assembling raw image: $OUTPUT"
rm -f "$OUTPUT"
truncate -s "${IMAGE_SIZE_MB}M" "$OUTPUT"
printf 'label: dos\nstart=2048, type=83\n' | sfdisk -q "$OUTPUT" >/dev/null
dd if="$BOOT_DIR/u-boot-sdboot.bin" of="$OUTPUT" bs=1024 seek=8 conv=notrunc status=none
dd if="$ROOTFS_IMG" of="$OUTPUT" bs=1M seek=1 conv=notrunc,sparse status=none

log "verifying image layout"
sfdisk -l "$OUTPUT" | sed -n '1,12p' || true

if [ "$MAKE_XZ" = 1 ]; then
  log "compressing with xz (this may take a while)"
  xz -T0 -6 -k -f "$OUTPUT"
  log "compressed image: ${OUTPUT}.xz"
fi

log "done: $OUTPUT ($(du -h "$OUTPUT" | awk '{print $1}'))"
cat <<EOF

Flash it to a microSD card (replace /dev/sdX; everything on it will be erased):
  sudo dd if="$OUTPUT" of=/dev/sdX bs=4M status=progress conv=fsync

On first boot, connect the USB serial console (/dev/ttyGS0 or /dev/cu.usbmodem*,
115200 baud), log in as root if needed and run:
  /root/cybook-setup.sh
EOF
