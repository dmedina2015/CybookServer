# Manual build (advanced reference)

Most people should use the prebuilt release image or the one-command builder described in the main [README](../README.md). This document keeps the manual, step-by-step explanation of what the image contains and how it is assembled, for debugging or custom builds without the scripts.

> The automated builder (`scripts/build-image.sh`) performs these same steps, including building the kernel, DTB and U-Boot from the tracked files in `boot/`.

## 1. Boot artifacts

Three binary files are required (all are produced by `scripts/build-boot.sh` from tracked sources/configs):

1. **`u-boot-sdboot.bin`** — U-Boot v2025.01 plus `boot/uboot/cybook_lev.patch`, using `boot/uboot/cybook_sd.config`. It is based on the `sun5i-a13-olinuxino-micro` DTS (`&mmc0` without `cd-gpios` and with `vmmc-supply = <&reg_vcc3v3>`). Its `CONFIG_BOOTCOMMAND` is:

   ```text
   setenv bootargs console=ttyGS0,115200 root=/dev/mmcblk0p1 rootwait rw rootfstype=ext4 loglevel=7 init=/init; load mmc 0:1 0x44000000 boot/zImage; load mmc 0:1 0x45000000 boot/sun5i-a13-cybook-muse.dtb; bootz 0x44000000 - 0x45000000 || reset
   ```

2. **`zImage`** — mainline Linux 6.12.4 for `sun5i`, built from `boot/kernel/cybook_kernel.config`, with the `rtl8xxxu` driver and the `rtlwifi/rtl8188eufw.bin` firmware (tracked in `boot/firmware/rtlwifi/`) built in via `CONFIG_EXTRA_FIRMWARE`.

3. **`sun5i-a13-cybook-muse.dtb`** — compiled from `boot/kernel/sun5i-a13-cybook-muse.dts`.

To build them manually:

```bash
scripts/build-boot.sh --output build/boot
# or, as root:
sudo -E scripts/build-image.sh --boot-dir build/boot ...
```

You can also obtain the Alpine 3.20.9 armv7 minirootfs directly from `https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/`.

## 2. Prepare the card (MBR + ext4 + U-Boot)

> **Warning:** everything on the target device is erased. Double-check `/dev/sdX`.

```bash
lsblk
sudo umount /dev/sdX* 2>/dev/null

# MBR, one partition starting at sector 2048 (1 MiB), type 83
sudo wipefs -a /dev/sdX
sudo dd if=/dev/zero of=/dev/sdX bs=1M count=4 conv=fsync
echo 'label: dos
start=2048, type=83' | sudo sfdisk /dev/sdX

# ext4 with U-Boot-compatible features
sudo mkfs.ext4 -L rootfs -O ^metadata_csum,^64bit,^orphan_file /dev/sdX1
# (drop ^orphan_file if your mkfs.ext4 is too old)

# U-Boot at the 8 KiB raw offset
sudo dd if=u-boot-sdboot.bin of=/dev/sdX bs=1024 seek=8 conv=notrunc,fsync
```

## 3. Populate the rootfs

```bash
sudo mkdir -p /mnt/rootfs
sudo mount /dev/sdX1 /mnt/rootfs

curl -LO https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/alpine-minirootfs-3.20.9-armv7.tar.gz
sudo tar -xzf alpine-minirootfs-3.20.9-armv7.tar.gz -C /mnt/rootfs

sudo mkdir -p /mnt/rootfs/boot
sudo cp zImage /mnt/rootfs/boot/zImage
sudo cp sun5i-a13-cybook-muse.dtb /mnt/rootfs/boot/sun5i-a13-cybook-muse.dtb
sudo cp u-boot-sdboot.bin /mnt/rootfs/boot/u-boot-sdboot.bin
sudo cp sdroot/init /mnt/rootfs/init
sudo chmod 755 /mnt/rootfs/init
```

Copy scripts, configs and setup helper:

```bash
sudo mkdir -p /mnt/rootfs/root/doom /mnt/rootfs/root/.config \
              /mnt/rootfs/root/.config/xfce4/xfconf/xfce-perchannel-xml \
              /mnt/rootfs/root/.config/xfce4/terminal /mnt/rootfs/root/.config/cybook \
              /mnt/rootfs/etc/lighttpd
sudo cp battery/battery.py battery/battery-web.py health-monitor.py sntp-sync.py \
        system-action.sh /mnt/rootfs/root/
sudo cp gui/start-gui.sh gui/gui-session.sh gui/stop-gui.sh /mnt/rootfs/root/
sudo cp doom/play-doom.sh doom/stop-doom.sh doom/play-doom-web.sh doom/stop-doom-web.sh /mnt/rootfs/root/
sudo cp doom/web/doom-web.py /mnt/rootfs/root/doom/
sudo cp scripts/cybook-setup.sh /mnt/rootfs/root/cybook-setup.sh
sudo ln -sf /root/cybook-setup.sh /mnt/rootfs/usr/bin/cybook-setup
sudo chmod 755 /mnt/rootfs/root/*.py /mnt/rootfs/root/*.sh /mnt/rootfs/root/doom/doom-web.py
sudo ln -sf /root/battery.py /mnt/rootfs/usr/bin/battery
sudo cp gui/xfce/xfce4-panel.xml gui/xfce/xfwm4.xml gui/xfce/xsettings.xml \
        /mnt/rootfs/root/.config/xfce4/xfconf/xfce-perchannel-xml/
sudo cp gui/xfce/terminalrc /mnt/rootfs/root/.config/xfce4/terminal/terminalrc
sudo cp motd /mnt/rootfs/etc/motd
sudo cp configs/webdav.conf /mnt/rootfs/etc/lighttpd/webdav.conf
```

## 4. Install packages into the ARM rootfs (chroot with QEMU)

```bash
sudo apt-get install -y qemu-user-static binfmt-support
sudo update-binfmts --enable qemu-arm || true

sudo cp "$(command -v qemu-arm-static)" /mnt/rootfs/usr/bin/
sudo cp /etc/resolv.conf /mnt/rootfs/etc/resolv.conf
sudo chroot /mnt/rootfs /usr/bin/qemu-arm-static /bin/sh
```

Inside the chroot:

```sh
apk update
# Core server
apk add ca-certificates python3 dropbear wpa_supplicant iw \
        lighttpd lighttpd-mod_auth lighttpd-mod_webdav \
        openssh-sftp-server rsync tailscale i2c-tools htop nano

# Optional: XFCE desktop + VNC
apk add xvfb x11vnc xterm xfce4-session xfwm4 xfce4-panel xfce4-settings \
        thunar xfce4-terminal xfce4-appfinder xfce4-taskmanager \
        xfce4-screenshooter xfce4-notifyd xfce4-clipman-plugin xarchiver \
        feh scrot numix-themes greybird-themes dbus dbus-x11 \
        font-dejavu font-misc-misc gsettings-desktop-schemas \
        adwaita-icon-theme hicolor-icon-theme galculator mousepad

# Optional: build Doom
apk add build-base libx11-dev xwd xwininfo
```

Exit the chroot when done.

## 5. Required configuration on the card

The prebuilt image starts with a first-boot helper: connect the USB serial console, run `/root/cybook-setup.sh`, answer the prompts and reboot. The builder script can also bake the same values using environment variables (see main README).

For a manual setup, create these files:

### 5.1 Network and Wi-Fi

`/etc/cybook.conf` (read automatically by `/init`):

```sh
CYBOOK_HOSTNAME=cybook
CYBOOK_IP=192.168.1.50
CYBOOK_NETMASK=255.255.255.0
CYBOOK_GW=192.168.1.1
CYBOOK_NOTIFY_HOST=
```

`/etc/wpa_supplicant.conf` (2.4 GHz only):

```sh
wpa_passphrase "YOUR_2G_SSID" "YOUR_WIFI_PASSWORD" > /etc/wpa_supplicant.conf
sed -i '1i ctrl_interface=/var/run/wpa_supplicant' /etc/wpa_supplicant.conf
chmod 600 /etc/wpa_supplicant.conf
```

### 5.2 SSH, host key and root password

```sh
mkdir -p /root/.ssh /etc/dropbear
chmod 700 /root /root/.ssh
vi /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys
dropbearkey -t ed25519 -f /etc/dropbear/dropbear_ed25519_host_key
chmod 600 /etc/dropbear/dropbear_ed25519_host_key
passwd root
```

### 5.3 WebDAV

Uses `configs/webdav.conf` (realm `Cybook Share`, user `share`). Create `/srv/share` and the digest file:

```sh
mkdir -p /srv/share
chown lighttpd:lighttpd /srv/share
chmod 2775 /srv/share
python3 - <<'PY' > /etc/lighttpd/webdav.htdigest
import hashlib
u, r, p = "share", "Cybook Share", "CHANGE_THIS_PASSWORD"
print("%s:%s:%s" % (u, r, hashlib.md5(("%s:%s:%s" % (u, r, p)).encode()).hexdigest()))
PY
chown root:lighttpd /etc/lighttpd/webdav.htdigest
chmod 640 /etc/lighttpd/webdav.htdigest
```

### 5.4 Swap file (512 MB)

```sh
dd if=/dev/zero of=/swapfile bs=1M count=512 status=none
chmod 600 /swapfile
mkswap -L swap /swapfile
```

### 5.5 Health Dashboard (portal) password

The portal (`battery-web.py`, port `8082`) is protected by HTTP Basic Auth with user `admin`. No manual file is required: on first start it creates `/root/portal-password.txt` with mode `600` containing a random password. Read it over SSH:

```sh
cat /root/portal-password.txt
```

Change the password by editing that file and restarting **Health Dashboard** from the portal (or reboot the device). To preset it before first boot, write the desired password to `/root/portal-password.txt` (`chmod 600`); alternatively set `CYBOOK_PORTAL_PASSWORD` when launching `battery-web.py` manually. A local `portal-password.txt` in the repository root is ignored by git and is never part of the image.

### 5.6 AdGuard Home (optional)

Download the official `AdGuardHome_linux_armv7.tar.gz` v1.0.2 release, extract it to `/opt/AdGuardHome`, and `chmod 700 /opt/AdGuardHome`. Configure it via `http://<ip>:3000`; `AdGuardHome.yaml` and `data/` stay on the card and are never committed.

Optional API filter importer: `AGH_PASS=... python3 adguard/import_filters.py` (expects `/tmp/ListasAdguard.json`).

### 5.7 VNC and Doom (optional)

```sh
mkdir -p /root/.vnc
x11vnc -storepasswd "YOUR_VNC_PASSWORD" /root/.vnc/passwd
chmod 600 /root/.vnc/passwd
```

For Doom, download Freedoom 0.13.0 (`freedoom1.wad`) and compile `doomgeneric-web` using `doom/web/Makefile.web` in `/root/doom`.

## 6. Finish, eject and boot

```sh
sync
sudo umount /mnt/rootfs
sudo eject /dev/sdX
```

Insert the card, power on normally, wait 15–40 s, then open `http://<CYBOOK_IP>:8082` (HTTP Basic Auth: user `admin`, password in `/root/portal-password.txt`) or `ssh root@<CYBOOK_IP>`. The portal tabs, API, protected paths and history are documented in [PORTAL.md](PORTAL.md).

### Tailscale

```sh
tailscale up
tailscale set --advertise-exit-node=false
for p in 22 3000 5900 8080 8082 8083; do
  tailscale serve --bg --tcp=$p tcp://127.0.0.1:$p
done
```

## Troubleshooting

- **Does not boot from SD:** check U-Boot was written at `seek=8`, partition 1 starts at sector 2048, and ext4 was created without `metadata_csum`/`64bit`/`orphan_file`.
- **No Wi-Fi:** check `iw dev wlan0 link`, `/etc/wpa_supplicant.conf`, 2.4 GHz network, and the built-in firmware.
- **AdGuard not responding:** wait 25–40 s; invalid clock prevents AdGuard from starting by design. Check `/root/sntp-sync.log` and `/tmp/adguard.log`.
- **Portal 401 / forgotten password:** user is `admin`; read the generated password with `cat /root/portal-password.txt`, or edit that file (`chmod 600`) and restart the portal. Direct API POSTs without `X-Requested-With: cybook-portal` return 403.
- **Clock drift / wrong History timestamps:** `/init` syncs over SNTP and falls back to the HTTP `Date` header when UDP/123 is blocked; a quiet `sntp-sync.py --quiet --once` re-syncs every 5 minutes. Force a sync with `/root/sntp-sync.py --once` and inspect `/root/sntp-sync.log`.
- **Low memory / OOM:** 512 MB swap is needed; avoid running XFCE together with AdGuard + Tailscale for long; stop heavy services first.
- **Portal shows stopped services:** use the Services card; see `/root/service-action.log`.
- **VNC does not start:** `/root/.vnc/passwd` missing or `CYBOOK_VNC_PASS` unset; see `/tmp/start-gui.log`.
- **WebDAV 401/403:** realm must be exactly `Cybook Share`; file permissions `root:lighttpd 640`; `/srv/share` owner `lighttpd`.
- **Hung device:** power off, remove the microSD card and power on to return to the original firmware. NAND is untouched.
