#!/bin/zsh
# Boot Linux into RAM on the Bookeen Lev/Cybook Muse via FEL (without touching NAND).
# Usage: with the device in FEL (hold the front button while plugging USB): ./fel-boot-linux.sh
# WARNING: the initrd size is embedded in the u-boot-felboot.bin bootcmd (CONFIG_BOOTCOMMAND).
set -e
BASE="${CYBOOK_BASE:-$(cd "$(dirname "$0")" && pwd)}"
K=$BASE/linux/build/arch/arm/boot/zImage
D=$BASE/linux/build/arch/arm/boot/dts/allwinner/sun5i-a13-cybook-muse.dtb
I=$BASE/initramfs/initramfs.cpio.gz
cd $BASE/sunxi-tools
./sunxi-fel -v uboot $BASE/u-boot-felboot.bin \
  write 0x44000000 $K \
  write 0x45000000 $D \
  write 0x46000000 $I
echo "Waiting for /dev/cu.usbmodem101 ..."
for i in {1..50}; do sleep 0.4; ls /dev/cu.usbmodem* 2>/dev/null && break; done
# then: ssh -i ~/.ssh/cybook_key root@<dhcp-ip>
#       or serial console: python3 $BASE/usbexec.py
