#!/usr/bin/env bash
# Build the three boot artifacts required by the Cybook Muse / Saraiva Lev SD image:
#   - zImage (mainline Linux 6.12.4, sun5i)
#   - sun5i-a13-cybook-muse.dtb
#   - u-boot-sdboot.bin (U-Boot v2025.01 with the Cybook patches)
#
# Usage: scripts/build-boot.sh [--output DIR] [--cache DIR] [--work DIR] [--force]
# Env:   JOBS (default: nproc), KERNEL_CROSS (arm-linux-gnueabihf-),
#        UBOOT_CROSS (arm-none-eabi-)
#
# Tested on Debian/Ubuntu Linux and in the GitHub Actions workflow.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$ROOT_DIR/build/boot"
CACHE_DIR="${CYBOOK_CACHE_DIR:-$ROOT_DIR/build/cache}"
WORK_DIR="${CYBOOK_WORK_DIR:-$ROOT_DIR/build/work-boot}"
FORCE=0

JOBS="${JOBS:-$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)}"
KERNEL_CROSS="${KERNEL_CROSS:-arm-linux-gnueabihf-}"
UBOOT_CROSS="${UBOOT_CROSS:-arm-none-eabi-}"

LINUX_VER="6.12.4"
UBOOT_VER="2025.01"
LINUX_URL="https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-${LINUX_VER}.tar.xz"
UBOOT_URL="https://github.com/u-boot/u-boot/archive/refs/tags/v${UBOOT_VER}.tar.gz"

usage() {
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --output) OUT_DIR="$2"; shift 2 ;;
    --cache) CACHE_DIR="$2"; shift 2 ;;
    --work) WORK_DIR="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

log() { printf '[build-boot] %s\n' "$*"; }
die() { printf '[build-boot] ERROR: %s\n' "$*" >&2; exit 1; }

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing command '$1'. On Debian/Ubuntu run: sudo apt-get install -y build-essential bc bison flex libssl-dev libelf-dev libfdt-dev gcc-arm-linux-gnueabihf gcc-arm-none-eabi binutils-arm-none-eabi device-tree-compiler swig python3-dev python3-setuptools python3-pyelftools xz-utils bzip2 curl patch"
}

for c in curl tar patch make gcc flex bison bc dtc "${KERNEL_CROSS}gcc" "${UBOOT_CROSS}gcc"; do
  need_cmd "$c"
done

mkdir -p "$OUT_DIR" "$CACHE_DIR" "$WORK_DIR"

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

BUILD_KERNEL=0
BUILD_UBOOT=0
if [ "$FORCE" = 1 ] || [ ! -s "$OUT_DIR/zImage" ] || [ ! -s "$OUT_DIR/sun5i-a13-cybook-muse.dtb" ] || [ ! -s "$OUT_DIR/u-boot-sdboot.bin" ]; then
  BUILD_KERNEL=1
  BUILD_UBOOT=1
fi

# ---------------- Linux kernel ----------------
if [ "$BUILD_KERNEL" = 1 ]; then
  LINUX_TAR="$CACHE_DIR/linux-${LINUX_VER}.tar.xz"
  download "$LINUX_URL" "$LINUX_TAR"

  log "extracting Linux ${LINUX_VER}"
  rm -rf "$WORK_DIR/linux"
  mkdir -p "$WORK_DIR/linux"
  tar -xJf "$LINUX_TAR" -C "$WORK_DIR/linux" --strip-components=1

  cp "$ROOT_DIR/boot/kernel/cybook_kernel.config" "$WORK_DIR/linux/.config"
  cp "$ROOT_DIR/boot/kernel/sun5i-a13-cybook-muse.dts" "$WORK_DIR/linux/arch/arm/boot/dts/allwinner/"
  if ! grep -q 'sun5i-a13-cybook-muse.dtb' "$WORK_DIR/linux/arch/arm/boot/dts/allwinner/Makefile"; then
    printf 'dtb-$(CONFIG_ARCH_SUNXI) += sun5i-a13-cybook-muse.dtb\n' >> "$WORK_DIR/linux/arch/arm/boot/dts/allwinner/Makefile"
  fi
  mkdir -p "$WORK_DIR/linux/firmware/rtlwifi"
  cp "$ROOT_DIR/boot/firmware/rtlwifi/rtl8188eufw.bin" "$WORK_DIR/linux/firmware/rtlwifi/"

  log "configuring kernel"
  make -C "$WORK_DIR/linux" ARCH=arm CROSS_COMPILE="$KERNEL_CROSS" olddefconfig >/dev/null

  log "building kernel zImage and DTBs (jobs=$JOBS)"
  make -C "$WORK_DIR/linux" -j"$JOBS" ARCH=arm CROSS_COMPILE="$KERNEL_CROSS" zImage dtbs

  cp "$WORK_DIR/linux/arch/arm/boot/zImage" "$OUT_DIR/zImage"
  cp "$WORK_DIR/linux/arch/arm/boot/dts/allwinner/sun5i-a13-cybook-muse.dtb" "$OUT_DIR/sun5i-a13-cybook-muse.dtb"
  log "kernel built"
fi

# ---------------- U-Boot ----------------
if [ "$BUILD_UBOOT" = 1 ]; then
  UBOOT_TAR="$CACHE_DIR/u-boot-${UBOOT_VER}.tar.gz"
  download "$UBOOT_URL" "$UBOOT_TAR"

  log "extracting U-Boot ${UBOOT_VER}"
  rm -rf "$WORK_DIR/uboot"
  mkdir -p "$WORK_DIR/uboot"
  tar -xzf "$UBOOT_TAR" -C "$WORK_DIR/uboot" --strip-components=1

  log "applying Cybook U-Boot patches"
  patch -p1 -d "$WORK_DIR/uboot" < "$ROOT_DIR/boot/uboot/cybook_lev.patch"

  # Python 3 compatibility for pylibfdt with newer SWIG releases and -py3.
  sed -i 's/PyString_FromString/PyUnicode_FromString/g; s/PyInt_AsLong/PyLong_AsLong/g' \
    "$WORK_DIR/uboot/scripts/dtc/pylibfdt/libfdt.i_shipped"
  if grep -q 'SWIG_OPTS="-I$(LIBFDT_srcdir) -I$(LIBFDT_srcdir)/.."' "$WORK_DIR/uboot/scripts/dtc/pylibfdt/Makefile"; then
    sed -i 's#SWIG_OPTS="-I$(LIBFDT_srcdir) -I$(LIBFDT_srcdir)/.."#SWIG_OPTS="-I$(LIBFDT_srcdir) -I$(LIBFDT_srcdir)/.. -py3"#' \
      "$WORK_DIR/uboot/scripts/dtc/pylibfdt/Makefile"
  fi

  cp "$ROOT_DIR/boot/uboot/cybook_sd.config" "$WORK_DIR/uboot/.config"

  log "configuring U-Boot"
  make -C "$WORK_DIR/uboot" ARCH=arm CROSS_COMPILE="$UBOOT_CROSS" olddefconfig >/dev/null

  log "building U-Boot (jobs=$JOBS)"
  make -C "$WORK_DIR/uboot" -j"$JOBS" ARCH=arm CROSS_COMPILE="$UBOOT_CROSS"

  cp "$WORK_DIR/uboot/u-boot-sunxi-with-spl.bin" "$OUT_DIR/u-boot-sdboot.bin"
  log "U-Boot built"
fi

[ -s "$OUT_DIR/zImage" ] || die "zImage missing from $OUT_DIR"
[ -s "$OUT_DIR/sun5i-a13-cybook-muse.dtb" ] || die "DTB missing from $OUT_DIR"
[ -s "$OUT_DIR/u-boot-sdboot.bin" ] || die "u-boot-sdboot.bin missing from $OUT_DIR"

log "boot artifacts ready in $OUT_DIR"
( cd "$OUT_DIR" && sha256sum zImage sun5i-a13-cybook-muse.dtb u-boot-sdboot.bin )
