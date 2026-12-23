#!/bin/zsh
# Boota Linux na RAM do Bookeen Lev/Cybook Muse via FEL (sem tocar na NAND).
# Uso: com o aparelho em FEL (segurar botao frontal ao plugar USB): ./fel-boot-linux.sh
# ATENCAO: o initrd size esta embutido no bootcmd do u-boot-felboot.bin (CONFIG_BOOTCOMMAND).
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
echo "Aguardando /dev/cu.usbmodem101 ..."
for i in {1..50}; do sleep 0.4; ls /dev/cu.usbmodem* 2>/dev/null && break; done
# depois: ssh -i ~/.ssh/cybook_key root@<ip-do-dhcp>
#         ou console serial: python3 $BASE/usbexec.py
