# Cybook Muse / Saraiva Lev — Linux server on a microSD card

[![Build SD card image](https://img.shields.io/github/actions/workflow/status/dmedina2015/CybookServer/release-image.yml?label=Build%20SD%20card%20image)](https://github.com/dmedina2015/CybookServer/actions/workflows/release-image.yml)
[![Latest release](https://img.shields.io/github/v/release/dmedina2015/CybookServer?display_name=tag&sort=semver)](https://github.com/dmedina2015/CybookServer/releases/latest)
![Platform](https://img.shields.io/badge/platform-Alpine%20Linux%20armv7-0d597f)
![Kernel](https://img.shields.io/badge/kernel-Linux%206.12.4-0b5394)
![Hardware](https://img.shields.io/badge/hardware-Cybook%20Muse%20%2F%20Saraiva%20Lev-2b6a4c)
[![License: GPL v3+](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)

<p align="center"><img src="docs/img/cybook-device.png" width="300" alt="Bookeen Cybook Muse / Saraiva Lev"></p>

Turns the **Bookeen Cybook Muse (Saraiva Lev, CYBOY4S-SA)** e-reader into a persistent Linux server running from a **microSD card**, **without writing to or erasing the original NAND**. This firmware does **not** write to or drive the e-ink display: the screen stays untouched (it keeps whatever was last shown by the original firmware). Remove the card and the device is a normal e-reader again.

![Health Dashboard portal](docs/img/portal-painel.png)

The system is **Alpine Linux armv7** with its own **Linux 6.12.4 kernel**, booted by a **U-Boot** written to the card. The Allwinner A13 BROM prefers the microSD over NAND, so Linux boots with no button press, no FEL, and no changes to the original firmware.

---

## Quick start: get or build the SD image

### Option A — download a prebuilt image (easiest)

Prebuilt images are attached to [GitHub Releases](../../releases/latest):

- `cybook-lev-sdcard.img.xz` — compressed 3 GiB raw SD card image
- `cybook-lev-sdcard.img.xz.sha256` — checksum

```bash
# verify the download
sha256sum -c cybook-lev-sdcard.img.xz.sha256

# decompress (~3 GiB)
xz -dk cybook-lev-sdcard.img.xz

# flash to the microSD card (replace /dev/sdX; EVERYTHING on it is erased)
sudo dd if=cybook-lev-sdcard.img of=/dev/sdX bs=4M status=progress conv=fsync
sync
```

On macOS/Windows you can also write `cybook-lev-sdcard.img` with [Raspberry Pi Imager](https://www.raspberrypi.com/software/) ("Use custom image") or [balenaEtcher](https://etcher.balena.io/).

Then go to **First boot** below.

### Option B — build in GitHub Actions (no local setup)

The workflow [`.github/workflows/release-image.yml`](.github/workflows/release-image.yml) builds kernel + DTB + U-Boot + rootfs + raw image on Ubuntu:

- **On a tag:** push a tag such as `v1.0.0` (`git tag v1.0.0 && git push origin v1.0.0`). The workflow creates a GitHub Release and uploads `cybook-lev-sdcard.img.xz` and its `.sha256` as release assets.
- **Manually:** in GitHub go to **Actions → Build SD card image → Run workflow**. When it finishes, download the `cybook-lev-sdcard-image` artifact.

### Option C — one-command local build (Linux)

Requirements: Debian/Ubuntu (or WSL2) with `sudo` and ~5 GB of free disk. On macOS, use Option B or a Linux VM.

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential bc bison flex libssl-dev libelf-dev libfdt-dev \
  gcc-arm-linux-gnueabihf gcc-arm-none-eabi binutils-arm-none-eabi \
  device-tree-compiler swig python3-dev python3-setuptools python3-pyelftools \
  qemu-user-static binfmt-support e2fsprogs fdisk xz-utils \
  curl ca-certificates patch bzip2
sudo update-binfmts --enable qemu-arm

git clone <this-repository> cybook-lev && cd cybook-lev
sudo -E ./scripts/build-image.sh --output out/cybook-lev-sdcard.img --xz
```

The script builds the kernel, DTB and U-Boot from the tracked sources/configs in `boot/`, downloads Alpine packages, configures the rootfs, installs the AdGuard Home binary, creates the 512 MB swap file and assembles the raw image (first run takes several minutes; later runs reuse cached downloads and boot artifacts).

Out of the box the image contains **no personal data**. You can bake your own settings with environment variables:

```bash
export WIFI_SSID="HomeWiFi"
export WIFI_PASS="my-wifi-password"
export CYBOOK_IP="192.168.1.50"
export SSH_PUBKEY_FILE="$HOME/.ssh/id_ed25519.pub"
sudo -E ./scripts/build-image.sh --xz
```

| Variable | Default | Purpose |
|---|---|---|
| `CYBOOK_HOSTNAME` | `cybook` | Hostname |
| `CYBOOK_IP` | `192.168.1.50` | Static IP on `wlan0` |
| `CYBOOK_NETMASK` | `255.255.255.0` | Netmask |
| `CYBOOK_GW` | `192.168.1.1` | Gateway |
| `CYBOOK_NOTIFY_HOST` | empty | Optional host receiving UDP `CYBOOK-IP <ip>` on port 9999 |
| `WIFI_SSID`, `WIFI_PASS` | empty | Creates `/etc/wpa_supplicant.conf` (2.4 GHz only) |
| `SSH_PUBKEY` / `SSH_PUBKEY_FILE` | empty | Installs `/root/.ssh/authorized_keys` |
| `ROOT_PASSWORD` | empty | Sets the root password |
| `VNC_PASS` | empty | Creates `/root/.vnc/passwd` (full image) |
| `WEBDAV_USER`, `WEBDAV_PASS` | `share`, empty | Creates `/etc/lighttpd/webdav.htdigest` |

Useful flags: `--minimal` (core packages only, no XFCE/Doom build tools), `--no-adguard`, `--image-size-mb N` (default 3072), `--boot-dir DIR` (use prebuilt `zImage`, DTB and `u-boot-sdboot.bin`), `--rebuild-boot`, `--xz`.

> Prefer doing every step by hand or debugging the build? See [docs/MANUAL_BUILD.md](docs/MANUAL_BUILD.md).

---

## First boot

1. Insert the microSD card into the Cybook and power it on normally (no button needed).
2. Wait ~15–40 s for Linux to boot.
3. If you did **not** bake Wi-Fi settings into the image, connect the micro-USB cable to a computer and open the serial console (`/dev/ttyGS0` on Linux, `/dev/cu.usbmodem*` on macOS, **115200 baud**). At the root shell run:

   ```sh
   /root/cybook-setup.sh
   ```

   It asks for hostname, static IP, Wi-Fi (2.4 GHz), SSH public key, root password, VNC password and WebDAV password, then reboot with `reboot`.

4. Access the portal at `http://<CYBOOK_IP>:8082` or SSH with `ssh root@<CYBOOK_IP>`. The portal uses HTTP Basic Auth: user `admin`, password generated on first start in `/root/portal-password.txt` on the card (read it with `ssh root@<CYBOOK_IP> cat /root/portal-password.txt`).
5. Optional remote access — log in to Tailscale once:

   ```sh
   tailscale up
   tailscale set --advertise-exit-node=false
   for p in 22 3000 5900 8080 8082 8083; do
     tailscale serve --bg --tcp=$p tcp://127.0.0.1:$p
   done
   ```

6. Optional AdGuard Home: open `http://<CYBOOK_IP>:3000` and complete the setup wizard (the binary is preinstalled; `AdGuardHome.yaml` is created on the card).

### What the image builder does

1. Builds `zImage` + `sun5i-a13-cybook-muse.dtb` from mainline Linux 6.12.4 using `boot/kernel/*` and the built-in `rtl8188eufw.bin` firmware.
2. Applies `boot/uboot/cybook_lev.patch` to U-Boot v2025.01, builds it with `boot/uboot/cybook_sd.config`, and produces `u-boot-sdboot.bin`.
3. Extracts Alpine 3.20.9 armv7, installs `apk` packages inside a QEMU ARM chroot, installs scripts/configs and generates the SSH host key.
4. Adds the 512 MB swap file, AdGuard Home binary, WebDAV config and the `/root/cybook-setup.sh` helper (the Health Dashboard password file `/root/portal-password.txt` is generated on first portal start).
5. Creates the MBR + ext4 partition, writes U-Boot at the 8 KiB raw offset and populates the rootfs with `mkfs.ext4 -d` (no loop devices needed).

### Releasing a new image

Bump nothing or update the tree, then:

```bash
git tag v1.0.0
git push origin v1.0.0
```

GitHub Actions builds the image and publishes the release automatically. Pull requests and manual workflow runs upload the image as a workflow artifact instead of a release.

---

## 1. Hardware

| Item | Specification |
|---|---|
| Model | Bookeen Cybook Muse (Saraiva Lev variant, `CYBOY4S-SA`) |
| SoC | Allwinner A13 (`sun5i`), 1× ARMv7 Cortex-A8 core |
| Memory | 256 MB RAM (~207 MB usable) |
| Storage | microSD on `mmc0` (image file is 3 GiB raw) |
| Wi-Fi | RTL8188EU, 2.4 GHz, internal USB (`wlan0`) |
| Power | AXP209 PMIC on I²C-0 (battery, charging and power-off) |
| USB | micro USB **client-only**: charging, FEL mode and serial console (`ttyGS0`) |
| Display | e-ink screen is **not written/driven** by this firmware (no framebuffer output) |
| Limitations | no RTC (clock via SNTP with HTTP `Date` fallback), no audio, no 5 V VBUS for USB host |
| NAND | untouched; Linux runs entirely from the microSD |

![System architecture](docs/img/arquitetura.svg)

> **Important:** this board does not provide 5 V on the OTG connector. Pendrives and powered hubs will not work without an external power source, and an OTG adapter is not needed for this project.

---

## 2. What it is for

With the card inserted, the device becomes a small home/personal server:

| Service | Port | Notes |
|---|---|---|
| **Health Dashboard** | `8082` | Dashboard, Processes, virtual Shell, Files, History with charts/CSV and service controls; HTTP Basic Auth |
| **AdGuard Home** | `53` (DNS) and `3000` (UI) | Ad blocking; DNS takes ~25–40 s to come back after starting |
| **SSH + SFTP** | `22` | `dropbear` + `openssh-sftp-server` |
| **WebDAV** | `8083` | `lighttpd` with digest auth, folder `/srv/share` |
| **Tailscale** | — | Remote access over a tailnet in `--tun=userspace-networking` + `tailscale serve` |
| **Monitoring** | — | `health-monitor.py` (battery/temperature/Wi-Fi/services every 30 s; CPU/memory/disk/temperature every 15 min) and `sntp-sync.py` (SNTP + HTTP `Date` fallback, quiet re-sync every 5 min) |
| **XFCE desktop via VNC** | `5900` | On demand, started from the portal; not started at boot |
| **Doom Web** | `8080` | `doomgeneric-web` + Freedoom in the browser; on demand |

The portal is protected by **HTTP Basic Auth** (`admin` + `/root/portal-password.txt`), and every mutating API call requires the `X-Requested-With: cybook-portal` header. It lets you **Start / Stop / Restart** services with contextual buttons (AdGuard Home and DNS are grouped in one card), inspect processes (Terminate / Force kill with confirmation), browse and manage files (protected system paths, typed confirmation for folders, upload/drag-and-drop), open an on-demand root shell, explore resource history with events and CSV export, run a speed test and safely **Reboot** or **Shut down** the device (`system-action.sh` stops AdGuard with `SIGTERM` and runs `sync` first). See [docs/PORTAL.md](docs/PORTAL.md) for tabs, API examples, security rules and troubleshooting.

![History tab of the portal](docs/img/portal-historico.png)

### Repository layout

```
battery/               battery.py (AXP209) and battery-web.py (full portal)
health-monitor.py      persistent health/temperature monitor and resource snapshots with rotation
sntp-sync.py           SNTP/HTTP clock synchronization (no RTC)
system-action.sh       safe reboot / poweroff through the AXP209
sdroot/init            microSD rootfs /init (generic template)
gui/                   on-demand XFCE desktop scripts and configs
doom/                  Doom scripts and web backend
usbhost/               DTS sources used during USB bring-up
boot/                  kernel config/DTS, U-Boot patch/config, Wi-Fi firmware
configs/               sanitized service config templates (WebDAV)
scripts/               build-boot.sh, build-image.sh and cybook-setup.sh
.github/workflows/     CI that builds and releases the SD card image
docs/                  portal guide (PORTAL.md), manual build reference and README images
fel-boot-linux.sh      alternative FEL boot (optional, for development)
usbexec.py             run commands through the USB serial console
motd                   login banner (with placeholders)
```

---

## 3. How the device boots

![Boot sequence](docs/img/boot.svg)

1. On power-up, the **A13 BROM** looks for an SD card on `mmc0` before trying NAND.
2. **U-Boot**, written at the 8 KiB raw offset, loads `/boot/zImage` and `/boot/sun5i-a13-cybook-muse.dtb` from the ext4 partition and runs the kernel with `root=/dev/mmcblk0p1 rootwait rw init=/init`.
3. **Linux 6.12.4** mounts the rootfs and runs `/init`.
4. `/init` brings up Wi-Fi, sets the static IP, synchronizes the clock over SNTP (falling back to the HTTP `Date` header if UDP/123 is unavailable) and keeps re-syncing quietly every 5 minutes, enables swap and starts the services in the background.
5. The USB serial console (`/dev/ttyGS0`) is only opened at the end; with no USB host connected, `/init` does not write to it, avoiding blocking battery-only boots.

To return to the original firmware, power off, remove the microSD card and power on again. **Nothing is written to NAND.**

---

## 4. What is left out of git — and needed on the card

`.gitignore` excludes credentials, personal data, build trees and binaries. The image builder generates or downloads most of these automatically. For manual builds, these are the items you must provide yourself:

| Ignored item | Purpose | How to get / create it |
|---|---|---|
| `linux/`, `bookeen-kernel/`, `bookeen-uboot/`, `sunxi-tools/`, `u-boot/`, `*.bin` (except tracked firmware), `*.dtb`, `usbhost/dtb.*` | Sources, toolchains and build outputs | The builder downloads Linux/U-Boot and compiles them from `boot/`; manual steps are in [docs/MANUAL_BUILD.md](docs/MANUAL_BUILD.md) |
| `initramfs/`, `sdroot/*` (except `sdroot/init`) | Full Alpine armv7 rootfs with `apk` packages | Builder installs packages automatically; manual list in [docs/MANUAL_BUILD.md](docs/MANUAL_BUILD.md) |
| `cybook_key`, `cybook_key.pub`, `*.key`, `*.pem`, `authorized_keys`, dropbear host key, `shadow` | SSH access and authentication | Builder generates a host key; provide `SSH_PUBKEY`/`ROOT_PASSWORD` or run `/root/cybook-setup.sh` on first boot |
| `/etc/wpa_supplicant.conf` | Wi-Fi connection (SSID and password) | Provide `WIFI_SSID`/`WIFI_PASS` or use `/root/cybook-setup.sh` |
| `webdav/`, `webdav.htdigest`, `/root/webdav-password.txt` | WebDAV credentials | `configs/webdav.conf` is tracked; provide `WEBDAV_PASS` or use `/root/cybook-setup.sh` |
| `portal-password.txt`, `/root/portal-password.txt` | Health Dashboard Basic Auth password (user `admin`) | Auto-generated with mode `600` on first portal start; read it on the card with `cat /root/portal-password.txt`; edit the file and restart the portal to change it |
| `adguard/*` (except `adguard/import_filters.py`), `/opt/AdGuardHome/*` | `AdGuardHome.yaml`, `data/` and filter lists | Builder downloads the AdGuard Home binary; configure it at `http://<ip>:3000` on first use |
| `/var/lib/tailscale/tailscaled.state` | `tailscale serve` config and login | Run `tailscale up` after first boot |
| `/root/.vnc/passwd`, `*.png`/`*.jpg` wallpapers | VNC password and wallpaper | Provide `VNC_PASS` or use `/root/cybook-setup.sh`; wallpaper is optional |
| `/root/doom/freedoom1.wad`, `doomgeneric*` binaries | Game data and compiled binaries | Optional; see manual guide / Doom section |
| `/swapfile` | 512 MB swap for AdGuard/large filter lists | Created automatically by the builder |
| `wireguard/`, `ddns/` | Backups of an old WireGuard/DDNS setup | **Not needed**: the current system uses Tailscale |
| `firmware/`, `nand/`, `fcc/`, `ramoops*`, `sdroot.tar.gz`, `axp209.pdf` | Device dumps, photos and personal backups | Not needed for SD boot |
| `NOTES.md`, `*.log`, `*.err`, `*.bak`, `*.pre-*` | Personal notes, logs and backups | Not needed |
| `gui/stage/` | Staging copy of GUI scripts | Not needed |

The images in `docs/img/` are the only image exception in `.gitignore`; personal screenshots remain ignored.

---

## 5. Tips and troubleshooting

- **It does not boot from SD:** check that U-Boot was written at `seek=8` (8 KiB), that partition 1 starts at sector 2048 and that `ext4` was created without `metadata_csum`/`64bit`/`orphan_file`.
- **No Wi-Fi:** check `iw dev wlan0 link`, the SSID/password in `/etc/wpa_supplicant.conf` and that the network is 2.4 GHz. The kernel must include the `rtl8188eufw.bin` firmware; `/init` also retries the `rtl8xxxu` bind as a fallback.
- **AdGuard not responding:** wait 25–40 s after boot/start; if the clock is wrong, `/init` intentionally does not start AdGuard. Check `/root/sntp-sync.log` and `/tmp/adguard.log`.
- **Low memory / OOM:** 256 MB is tight. The 512 MB swap file is required for AdGuard. Avoid running the XFCE desktop alongside AdGuard + Tailscale for long periods; stop heavy services from the portal before opening VNC. `oom_score_adj` protects essential services and sacrifices the GUI first.
- **Portal shows stopped services:** use the buttons in the Services card; the log is at `/root/service-action.log`.
- **Portal asks for a password / 401:** user is `admin`; the password is in `/root/portal-password.txt` (auto-generated on first start). After editing that file, restart **Health Dashboard** from the portal or reboot. If a direct API POST returns 403, include `X-Requested-With: cybook-portal`.
- **Clock drift or wrong History timestamps:** there is no RTC; `/init` syncs over SNTP and falls back to the HTTP `Date` header, then re-syncs quietly every 5 minutes. Check `/root/sntp-sync.log`; to force a sync run `/root/sntp-sync.py --once`.
- **VNC does not start:** `/root/.vnc/passwd` is missing (or `CYBOOK_VNC_PASS` is unset); check `/tmp/start-gui.log`.
- **WebDAV 401/403:** make sure `webdav.htdigest` uses the exact realm `Cybook Share`, permissions are `root:lighttpd 640` and `/srv/share` has the right owner.
- **Device hung / reset:** power off, remove the microSD card and power on to return to the original firmware. No NAND reflash is needed.
- **Build errors:** run `sudo -E ./scripts/build-image.sh --rebuild-boot --output out/test.img` to see full compiler output; dependencies for Ubuntu/Debian are listed in the Quick start section.

## 6. License

This project is licensed under the **GNU General Public License v3.0 or later**
(`GPL-3.0-or-later`). See [LICENSE](LICENSE) for the full text.

You are free to use, study, share and modify it. If you distribute modified
versions (including prebuilt SD card images), you must make the corresponding
source available under the same license.

Third-party components:

- `boot/uboot/cybook_lev.patch` and `boot/uboot/cybook_sd.config` are derived
  from U-Boot v2025.01 (`GPL-2.0-or-later`), which is compatible with
  `GPL-3.0-or-later`.
- `boot/kernel/sun5i-a13-cybook-muse.dts` carries its original
  `SPDX-License-Identifier: GPL-2.0+`.
- `boot/firmware/rtlwifi/rtl8188eufw.bin` is Realtek firmware redistributed
  under the linux-firmware `LICENCE.rtlwifi_firmware.txt` terms; it is **not**
  covered by the project's GPL license (see
  [boot/firmware/rtlwifi/README.md](boot/firmware/rtlwifi/README.md)).
- Linux, U-Boot, Alpine packages, AdGuard Home, Tailscale and Freedoom are
  downloaded or built from their own upstream sources and remain under their
  respective licenses.

Copyright (C) 2026 Daniel Medina.

## 7. Security

- Never commit `cybook_key`, passwords, `NOTES.md`, Wi-Fi/WebDAV/AdGuard/Tailscale configs or device dumps; `.gitignore` already blocks those paths.
- The public release image contains no personal data, no SSH keys and no default passwords. Configure it on first boot with `/root/cybook-setup.sh` or bake your own values with the environment variables above.
- The portal, AdGuard, WebDAV, VNC and SSH are meant for LAN/tailnet use. The portal is protected by HTTP Basic Auth and requires `X-Requested-With: cybook-portal` on all POST requests (CSRF guard), and file deletion is blocked for top-level and system paths, but the root shell/Files features are still powerful — use Tailscale for remote access and keep the exit node disabled.
- Before publishing a fork, run `git status --ignored` and review what is being tracked.
