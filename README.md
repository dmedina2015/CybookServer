# Cybook Muse / Saraiva Lev — servidor Linux no microSD

Transforma o e-reader **Bookeen Cybook Muse (Saraiva Lev, CYBOY4S-SA)** em um servidor Linux persistente que roda do **microSD**, **sem gravar nem apagar a NAND original**. O aparelho continua sendo um e-reader normal quando o cartão é removido.

![Painel do portal de saúde](docs/img/portal-painel.png)

O sistema é um **Alpine Linux armv7** com **kernel 6.12.4** próprio, inicializado por um **U-Boot** gravado no cartão. O BROM do Allwinner A13 dá preferência ao microSD antes da NAND, então o Linux sobe sem botão, sem FEL e sem modificar o firmware original.

---

## 1. Hardware

| Item | Especificação |
|---|---|
| Modelo | Bookeen Cybook Muse (variante Saraiva Lev, `CYBOY4S-SA`) |
| SoC | Allwinner A13 (`sun5i`), 1 núcleo ARMv7 Cortex-A8 |
| Memória | 256 MB de RAM (~207 MB utilizáveis) |
| Armazenamento | microSD no `mmc0` (referência: cartão de 16 GB) |
| Wi-Fi | RTL8188EU, 2,4 GHz, USB interno (`wlan0`) |
| Energia | PMIC AXP209 em I²C-0 (bateria, carga e desligamento) |
| USB | micro USB **client-only**: carga, modo FEL e console serial (`ttyGS0`) |
| Limitações | sem RTC (relógio via SNTP), sem áudio, sem VBUS 5 V para USB host |
| NAND | preservada; o Linux roda 100% do microSD |

![Arquitetura do sistema](docs/img/arquitetura.svg)

> **Importante:** esta placa não fornece 5 V no conector OTG. Pendrives e hubs alimentados não funcionam sem fonte externa, e o adaptador OTG não é necessário para o funcionamento deste projeto.

---

## 2. Para que serve

Com o cartão inserido, o aparelho vira um pequeno servidor de casa/rede pessoal:

| Serviço | Porta | Observações |
|---|---|---|
| **Portal de Saúde** | `8082` | Painel, Processos, Shell virtual, Arquivos e Histórico com gráficos |
| **AdGuard Home** | `53` (DNS) e `3000` (UI) | Bloqueio de anúncios; leva ~25–40 s para o DNS voltar após iniciar |
| **SSH + SFTP** | `22` | `dropbear` + `openssh-sftp-server` |
| **WebDAV** | `8083` | `lighttpd` com autenticação digest, pasta `/srv/share` |
| **Tailscale** | — | Acesso remoto via tailnet em `--tun=userspace-networking` + `tailscale serve` |
| **Monitoramento** | — | `health-monitor.py` (saúde a cada 30 s, recursos a cada 15 min) e `sntp-sync.py` |
| **Desktop XFCE via VNC** | `5900` | Sob demanda, iniciado pelo portal; não sobe no boot |
| **Doom Web** | `8080` | `doomgeneric-web` + Freedoom no navegador; sob demanda |

O portal permite **Iniciar / Parar / Reiniciar** AdGuard, DNS, portal, WebDAV, SSH, Tailscale, Doom e VNC, além de **Reiniciar** e **Desligar** com segurança (o `system-action.sh` encerra o AdGuard com `SIGTERM` e faz `sync` antes).

![Aba Histórico do portal](docs/img/portal-historico.png)

### O que existe no repositório

```
battery/               battery.py (AXP209) e battery-web.py (portal completo)
health-monitor.py      monitor de saúde e snapshots de recursos com rotação
sntp-sync.py           sincronização de relógio via SNTP
system-action.sh       reboot / poweroff seguro pelo AXP209
sdroot/init            /init do rootfs no microSD (versão genérica)
gui/                   scripts e configs do desktop XFCE sob demanda
doom/                  scripts e backend web do Doom
usbhost/               fontes DTS usadas no bring-up do USB
fel-boot-linux.sh      boot alternativo via FEL (opcional, para desenvolvimento)
usbexec.py             executa comandos pelo console serial USB
motd                   banner de login (com placeholders)
docs/img/              imagens deste README
```

---

## 3. Como o aparelho inicia

![Sequência de boot](docs/img/boot.svg)

1. Ao ligar, o **BROM do A13** procura um cartão SD no `mmc0` antes de tentar a NAND.
2. O **U-Boot** gravado no offset de 8 KiB carrega `/boot/zImage` e `/boot/sun5i-a13-cybook-muse.dtb` da partição ext4 e executa o kernel com `root=/dev/mmcblk0p1 rootwait rw init=/init`.
3. O **Linux 6.12.4** monta o rootfs e executa `/init`.
4. O `/init` sobe o Wi-Fi, configura IP fixo, sincroniza o relógio por SNTP, ativa o swap e inicia os serviços em background.
5. O console serial USB (`/dev/ttyGS0`) só é aberto no final; sem host USB conectado o `/init` não escreve no console, evitando travar o boot na bateria.

Para voltar ao firmware original, basta desligar, remover o microSD e ligar novamente. **Nada é escrito na NAND.**

---

## 4. O que ficou fora do git — e é necessário no cartão

O `.gitignore` exclui credenciais, dados pessoais, build trees e binários. Para o sistema funcionar, estes itens precisam existir **no cartão** (ou ser gerados por você). Os opcionais estão marcados como tal.

| Item ignorado | Para que serve | Como obter / criar |
|---|---|---|
| `linux/`, `bookeen-kernel/`, `bookeen-uboot/`, `sunxi-tools/`, `u-boot/`, `*.bin`, `*.dtb`, `usbhost/dtb.*` | Fontes, toolchains e artefatos de build | Compile ou obtenha `u-boot-sdboot.bin`, `zImage` e o DTB (seção 5.1) |
| `initramfs/`, `sdroot/*` (exceto `sdroot/init`) | Rootfs Alpine armv7 completo, com os pacotes `apk` | Extraia o Alpine minirootfs e instale os pacotes (seções 5.3 e 5.4) |
| `cybook_key`, `cybook_key.pub`, `*.key`, `*.pem`, `/root/.ssh/authorized_keys`, `/etc/dropbear/*host_key`, `/etc/shadow` | Acesso SSH e autenticação | Gere suas próprias chaves e senhas (seção 5.5.2) |
| `/etc/wpa_supplicant.conf` | Conexão Wi-Fi (SSID e senha) | Gere com `wpa_passphrase` (seção 5.5.1) |
| `webdav/`, `/etc/lighttpd/webdav.conf`, `/etc/lighttpd/webdav.htdigest`, `/root/webdav-password.txt` | Configuração e senha do WebDAV | Use o modelo da seção 5.5.3 |
| `adguard/*` (exceto `adguard/import_filters.py`), `/opt/AdGuardHome/*` | Binário, `AdGuardHome.yaml`, `data/` e listas de filtros | Baixe o AdGuard Home v1.0.2 armv7 e configure (seção 5.5.5) |
| `/var/lib/tailscale/tailscaled.state` | Login e configuração do `tailscale serve` | Faça login após o primeiro boot (seção 5.6.1) |
| `/root/.vnc/passwd`, `gui/xfce/wallpaper.png`, `*.png`/`*.jpg` | Senha do VNC e papel de parede | Gere a senha e, se quiser, copie um wallpaper (seção 5.5.6) |
| `/root/doom/freedoom1.wad`, `/root/doom/doomgeneric*` | Jogo e binários compilados | Baixe o Freedoom e compile com `doom/web/` (seção 5.5.7) |
| `/swapfile` | Swap de 512 MB para o AdGuard/listas grandes | Crie no cartão (seção 5.5.4) |
| `wireguard/`, `ddns/` | Backups de uma configuração antiga de WireGuard/DDNS | **Não são necessários**: o sistema atual usa Tailscale |
| `firmware/`, `nand/`, `fcc/`, `ramoops*`, `sdroot.tar.gz`, `axp209.pdf` | Dumps do aparelho, fotos e backups pessoais | Não são necessários para o boot pelo SD |
| `NOTES.md`, `*.log`, `*.err`, `*.bak`, `*.pre-*` | Notas pessoais, logs e backups | Não são necessários |
| `gui/stage/` | Cópia de staging dos scripts do GUI | Não é necessário |

As imagens em `docs/img/` são a única exceção de imagens no `.gitignore`; capturas de tela pessoais continuam ignoradas.

---

## 5. Passo a passo: gravar o microSD e subir o sistema

> Os comandos abaixo usam Linux como referência (mais simples por causa do `ext4` e do `chroot` ARM). No macOS, use `diskutil` para identificar/desmontar o cartão e um container Linux ARM (`docker run --platform linux/arm/v7 ...`) para o `chroot`. **Confira o dispositivo do cartão antes de qualquer `dd` — tudo nele será apagado.**

### 5.1 Artefatos de boot

Você precisa de três arquivos (todos fora do git por serem binários de build):

1. **`u-boot-sdboot.bin`** — U-Boot v2025.01 com os patches de USB/gadget e PHY desta placa, usando a DTS baseada na `sun5i-a13-olinuxino-micro` (`&mmc0` sem `cd-gpios` e com `vmmc-supply = <&reg_vcc3v3>`). O `CONFIG_BOOTCOMMAND` do build de referência é:

   ```text
   setenv bootargs console=ttyGS0,115200 root=/dev/mmcblk0p1 rootwait rw rootfstype=ext4 loglevel=7 init=/init; load mmc 0:1 0x44000000 boot/zImage; load mmc 0:1 0x45000000 boot/sun5i-a13-cybook-muse.dtb; bootz 0x44000000 - 0x45000000 || reset
   ```

2. **`zImage`** — Linux 6.12.4 mainline para `sun5i`, compilado com `armv7-linux-gnueabihf-`, sem módulos, com `MMC_SUNXI`, `EXT4`, `VFAT/FAT`, `USB_STORAGE`, `sunxi-wdt`, `pstore/ramoops`, `IPV6`, `TUN` e o driver `rtl8xxxu` com o firmware `rtlwifi/rtl8188eufw.bin` embutido via `CONFIG_EXTRA_FIRMWARE` (evita corrida do firmware no boot).

3. **`sun5i-a13-cybook-muse.dtb`** — compilado a partir da DTS em `usbhost/sun5i-a13-cybook-muse.dts.peripheral` (ou da árvore do kernel). Ela habilita `mmc0` com regulador 3,3 V, `i2c0` (AXP209), `usb_otg` em `peripheral` (console `ttyGS0`) e `ehci0/ohci0` (Wi-Fi interno).

Também será usado o **rootfs base Alpine 3.20.9 armv7** (minirootfs), baixado de `https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/`.

### 5.2 Preparar o cartão (MBR + ext4 + U-Boot)

```bash
# 1) Identifique o cartão (ex.: /dev/sdX). NÃO use a partição (/dev/sdX1) nos comandos de disco.
lsblk
sudo umount /dev/sdX* 2>/dev/null

# 2) Limpe o início do cartão e crie MBR com 1 partição começando no setor 2048 (1 MiB), tipo 83 (Linux)
sudo wipefs -a /dev/sdX
sudo dd if=/dev/zero of=/dev/sdX bs=1M count=4 conv=fsync
echo 'label: dos
start=2048, type=83' | sudo sfdisk /dev/sdX
# Alternativa interativa: sudo fdisk /dev/sdX  → o, n (primária 1, início 2048, fim padrão), t (83), w

# 3) Formate em ext4 com as flags compatíveis com o U-Boot
sudo mkfs.ext4 -L rootfs -O ^metadata_csum,^64bit,^orphan_file /dev/sdX1
# (se o seu mkfs.ext4 for antigo e não conhecer ^orphan_file, remova essa flag)

# 4) Grave o U-Boot na área crua, no offset de 8 KiB
sudo dd if=u-boot-sdboot.bin of=/dev/sdX bs=1024 seek=8 conv=notrunc,fsync
```

O layout resultante fica assim:

![Layout do microSD](docs/img/sdcard.svg)

### 5.3 Montar o rootfs e copiar o sistema

```bash
# Monte a partição 1 (a primeira partição começa em 1 MiB)
sudo mkdir -p /mnt/rootfs
sudo mount /dev/sdX1 /mnt/rootfs

# Extraia o Alpine minirootfs armv7 3.20.9
curl -LO https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/armv7/alpine-minirootfs-3.20.9-armv7.tar.gz
sudo tar -xzf alpine-minirootfs-3.20.9-armv7.tar.gz -C /mnt/rootfs

# Kernel, DTB e cópia do U-Boot
sudo mkdir -p /mnt/rootfs/boot
sudo cp zImage /mnt/rootfs/boot/zImage
sudo cp sun5i-a13-cybook-muse.dtb /mnt/rootfs/boot/sun5i-a13-cybook-muse.dtb
sudo cp u-boot-sdboot.bin /mnt/rootfs/boot/u-boot-sdboot.bin

# /init (versão genérica do repositório)
sudo cp sdroot/init /mnt/rootfs/init
sudo chmod 755 /mnt/rootfs/init
```

Copie os scripts para o que o `/init` e o portal esperam encontrar em `/root/`:

```bash
sudo mkdir -p /mnt/rootfs/root/doom /mnt/rootfs/root/.config
sudo cp battery/battery.py battery/battery-web.py health-monitor.py sntp-sync.py \
        system-action.sh /mnt/rootfs/root/
sudo cp gui/start-gui.sh gui/gui-session.sh gui/stop-gui.sh /mnt/rootfs/root/
sudo cp doom/play-doom.sh doom/stop-doom.sh doom/play-doom-web.sh doom/stop-doom-web.sh /mnt/rootfs/root/
sudo cp doom/web/doom-web.py /mnt/rootfs/root/doom/
sudo chmod 755 /mnt/rootfs/root/*.py /mnt/rootfs/root/*.sh /mnt/rootfs/root/doom/doom-web.py
sudo ln -sf /root/battery.py /mnt/rootfs/usr/bin/battery   # comando opcional "battery --json"
```

Configs do XFCE (arquivos versionados em `gui/xfce/`):

```bash
sudo mkdir -p /mnt/rootfs/root/.config/xfce4/xfconf/xfce-perchannel-xml \
              /mnt/rootfs/root/.config/xfce4/terminal \
              /mnt/rootfs/root/.config/cybook
sudo cp gui/xfce/xfce4-panel.xml gui/xfce/xfwm4.xml gui/xfce/xsettings.xml \
        /mnt/rootfs/root/.config/xfce4/xfconf/xfce-perchannel-xml/
sudo cp gui/xfce/terminalrc /mnt/rootfs/root/.config/xfce4/terminal/terminalrc
```

### 5.4 Instalar os pacotes no rootfs ARM (chroot com QEMU)

O rootfs é ARMv7; o jeito mais prático no PC é usar `qemu-user-static` + `chroot` (no macOS, um container `--platform linux/arm/v7`). Em um host Linux com `qemu-user-static` instalado:

```bash
sudo cp "$(command -v qemu-arm-static)" /mnt/rootfs/usr/bin/
sudo cp /etc/resolv.conf /mnt/rootfs/etc/resolv.conf
sudo mount --bind /dev /mnt/rootfs/dev
sudo mount -t proc proc /mnt/rootfs/proc
sudo mount -t sysfs sysfs /mnt/rootfs/sys
sudo chroot /mnt/rootfs /usr/bin/qemu-arm-static /bin/sh
```

Dentro do chroot:

```sh
apk update
# Núcleo do servidor
apk add ca-certificates python3 dropbear wpa_supplicant iw \
        lighttpd lighttpd-mod_auth lighttpd-mod_webdav \
        openssh-sftp-server rsync tailscale i2c-tools htop nano

# Opcional: desktop XFCE + VNC
apk add xvfb x11vnc xterm xfce4-session xfwm4 xfce4-panel xfce4-settings \
        thunar xfce4-terminal xfce4-appfinder xfce4-taskmanager \
        xfce4-screenshooter xfce4-notifyd xfce4-clipman-plugin xarchiver \
        feh scrot numix-themes greybird-themes dbus dbus-x11 \
        font-dejavu font-misc-misc gsettings-desktop-schemas \
        adwaita-icon-theme hicolor-icon-theme galculator mousepad

# Opcional: compilar o Doom (build-base; libx11-dev só para a versão VNC)
apk add build-base libx11-dev xwd xwininfo
```

> O rootfs de referência também tinha os binários `dropbear`, `wpa_supplicant` e `iw` copiados do initramfs; instalá-los via `apk` é equivalente e mais limpo.

### 5.5 Configurações obrigatórias no cartão (fora do git)

Ainda no chroot (ou pelos caminhos `/mnt/rootfs/...` no host). Os arquivos abaixo contêm **segredos ou dados da sua rede** e por isso não entram no repositório.

#### 5.5.1 Rede e Wi-Fi

Edite `/init` no topo **ou** crie `/etc/cybook.conf` (lido automaticamente pelo `/init`):

```sh
cat > /etc/cybook.conf <<'EOF'
CYBOOK_HOSTNAME=cybook
CYBOOK_IP=192.168.1.50
CYBOOK_NETMASK=255.255.255.0
CYBOOK_GW=192.168.1.1
# opcional: host que recebe um UDP "CYBOOK-IP <ip>" na porta 9999 (vazio desativa)
CYBOOK_NOTIFY_HOST=
EOF
```

Wi-Fi (obrigatório para o servidor ficar acessível sem console):

```sh
wpa_passphrase "SUA_REDE_2G" "SUA_SENHA_WIFI" > /etc/wpa_supplicant.conf
sed -i '1i ctrl_interface=/var/run/wpa_supplicant' /etc/wpa_supplicant.conf
chmod 600 /etc/wpa_supplicant.conf
```

> O RTL8188EU só funciona em **2,4 GHz**. Prefira canais 1, 6 ou 11; o canal 8 causou queda de taxa para 1 Mbps nos testes.

#### 5.5.2 SSH, chave de host e senha do root

```sh
mkdir -p /root/.ssh /etc/dropbear
chmod 700 /root /root/.ssh
# cole a SUA chave pública (equivalente ao cybook_key.pub, que não é versionado)
vi /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys

# chave de host do dropbear (o /init sobe dropbear sem -R, então ela precisa existir)
dropbearkey -t ed25519 -f /etc/dropbear/dropbear_ed25519_host_key
chmod 600 /etc/dropbear/dropbear_ed25519_host_key

# senha do root (opcional se você usa só chave SSH; o hash fica em /etc/shadow)
passwd root
```

#### 5.5.3 WebDAV (lighttpd)

```sh
mkdir -p /srv/share
chown lighttpd:lighttpd /srv/share
chmod 2775 /srv/share
cat > /etc/lighttpd/webdav.conf <<'EOF'
server.modules = (
    "mod_accesslog",
    "mod_auth",
    "mod_authn_file",
    "mod_webdav",
    "mod_dirlisting",
    "mod_staticfile"
)

server.port               = 8083
server.bind               = "0.0.0.0"
server.document-root      = "/srv/share"
server.upload-dirs        = ( "/tmp" )
server.pid-file           = "/tmp/lighttpd.pid"
server.errorlog           = "/tmp/lighttpd-error.log"
server.username           = "lighttpd"
server.groupname          = "lighttpd"

dir-listing.activate      = "enable"

auth.backend              = "htdigest"
auth.backend.htdigest.userfile = "/etc/lighttpd/webdav.htdigest"
auth.require              = ( "/" =>
    ( "method"  => "digest",
      "realm"   => "Cybook Share",
      "require" => "valid-user"
    )
)

webdav.activate           = "enable"
webdav.is-readonly        = "disable"
webdav.sqlite-db-name     = "/tmp/lighttpd-webdav.sqlite"

mimetype.assign = (
    ".txt"  => "text/plain; charset=utf-8",
    ".html" => "text/html; charset=utf-8",
    ".css"  => "text/css",
    ".js"   => "text/javascript",
    ".json" => "application/json",
    ".pdf"  => "application/pdf",
    ".epub" => "application/epub+zip",
    ""      => "application/octet-stream"
)
EOF

# usuário:realm:md5(usuario:realm:senha)  — troque USUARIO e SENHA
python3 - <<'PY' > /etc/lighttpd/webdav.htdigest
import hashlib
u, r, p = "share", "Cybook Share", "TROQUE_ESTA_SENHA"
print(f"{u}:{r}:{hashlib.md5(f'{u}:{r}:{p}'.encode()).hexdigest()}")
PY
chown root:lighttpd /etc/lighttpd/webdav.htdigest
chmod 640 /etc/lighttpd/webdav.htdigest
```

#### 5.5.4 Swap de 512 MB

```sh
dd if=/dev/zero of=/swapfile bs=1M count=512 status=none
chmod 600 /swapfile
mkswap -L swap /swapfile
```

O `/init` ativa `/swapfile` automaticamente com `swapon`.

#### 5.5.5 AdGuard Home (opcional, mas usado pelo portal)

```sh
mkdir -p /opt/AdGuardHome
# baixe o release oficial v1.0.2 Linux armv7 e extraia em /opt/AdGuardHome
# https://github.com/AdguardTeam/AdGuardHome/releases/download/v1.0.2/AdGuardHome_linux_armv7.tar.gz
chmod 700 /opt/AdGuardHome
```

O `/init` só inicia o AdGuard se o relógio estiver válido (`date +%Y >= 2025`), depois do SNTP, para não apagar o `stats.db`. O `AdGuardHome.yaml` (senha admin com hash, filtros, DHCP) e a pasta `data/` são gerados no primeiro acesso à UI `http://<ip>:3000` ou via API `/control/install/configure`; **não são versionados**. O portal espera o binário em `/opt/AdGuardHome/AdGuardHome` e o config em `/opt/AdGuardHome/AdGuardHome.yaml`.

Para importar uma lista de filtros via API (opcional), use `adguard/import_filters.py` com `AGH_PASS` definido e o JSON em `/tmp/ListasAdguard.json`; desative filtros grandes em vez de apagá-los se faltar RAM.

#### 5.5.6 Desktop XFCE via VNC (opcional)

```sh
mkdir -p /root/.vnc
x11vnc -storepasswd "SUA_SENHA_VNC" /root/.vnc/passwd
chmod 600 /root/.vnc/passwd
```

O `start-gui.sh` também aceita `CYBOOK_VNC_PASS` na primeira execução se `/root/.vnc/passwd` não existir. O wallpaper em `/root/.config/cybook/wallpaper.png` é opcional (imagem ignorada no git). O desktop **não sobe no boot**: use os botões do portal ou `/root/start-gui.sh` / `/root/stop-gui.sh`.

#### 5.5.7 Doom Web (opcional)

Baixe o Freedoom 0.13.0 (`freedoom1.wad`, ~28,8 MB) e compile o `doomgeneric` com o backend web do repositório:

```sh
# com as fontes do doomgeneric em /root/doom (não versionadas)
cp doomgeneric_web.c Makefile.web /root/doom/    # vindos de doom/web/
cd /root/doom
make -f Makefile.web                              # gera ./doomgeneric-web
```

O script `/root/play-doom-web.sh` procura `doomgeneric-web`, `freedoom1.wad` e `doom-web.py` em `/root/doom`. Para a versão no VNC, compile o `doomgeneric` normal com backend Xlib (`libx11-dev`).

### 5.6 Finalizar, ejetar e ligar

```sh
# saia do chroot, se estiver nele
sync
sudo umount /mnt/rootfs/dev /mnt/rootfs/proc /mnt/rootfs/sys 2>/dev/null
sudo umount /mnt/rootfs
sudo eject /dev/sdX
```

1. Insira o microSD no Cybook e ligue normalmente (sem segurar botão).
2. Aguarde o boot (~15–40 s; o AdGuard leva mais 25–40 s para o DNS responder).
3. Acesse `http://<CYBOOK_IP>:8082` no navegador ou `ssh root@<CYBOOK_IP>`.

Se precisar acompanhar o boot sem rede, conecte o micro USB ao computador: o console serial aparece como `/dev/ttyGS0` no Linux ou `/dev/cu.usbmodem*` no macOS (115200 baud). O `usbexec.py` do repositório ajuda a enviar comandos por essa porta (`CYBOOK_USB=/dev/cu.usbmodem101 python3 usbexec.py 'uname -a'`).

### 5.7 Pós-instalação

#### Tailscale (acesso remoto)

O `tailscaled` já sobe pelo `/init` em `--tun=userspace-networking`. Após o primeiro boot, faça login uma vez (o estado fica em `/var/lib/tailscale/tailscaled.state`, fora do git):

```sh
tailscale up
tailscale set --advertise-exit-node=false   # exit node desativado (recomendado neste hardware)
for p in 22 3000 5900 8080 8082 8083; do
  tailscale serve --bg --tcp=$p tcp://127.0.0.1:$p
done
tailscale status
```

Os serviços continuam ouvindo apenas na LAN/tailnet; não exponha essas portas diretamente na internet.

---

## 6. Dicas e solução de problemas

- **Não inicializa pelo SD:** confirme que o U-Boot foi gravado em `seek=8` (8 KiB), que a partição 1 começa no setor 2048 e que o `ext4` foi criado sem `metadata_csum`/`64bit`/`orphan_file`.
- **Sem Wi-Fi:** verifique `iw dev wlan0 link`, o SSID/senha em `/etc/wpa_supplicant.conf` e se a rede é 2,4 GHz. O kernel deve ter o firmware `rtl8188eufw.bin` embutido; o `/init` ainda tenta refazer o bind do `rtl8xxxu` como fallback.
- **AdGuard não responde:** aguarde 25–40 s após o boot/início; se o relógio estiver incorreto o `/init` propositalmente não inicia o AdGuard. Veja `/root/sntp-sync.log` e `/tmp/adguard.log`.
- **Pouca memória / OOM:** 256 MB é apertado. O swap de 512 MB é obrigatório para o AdGuard. Evite rodar desktop XFCE junto com AdGuard + Tailscale por muito tempo; pare serviços pesados pelo portal antes de abrir o VNC. O `oom_score_adj` protege os serviços essenciais e sacrifica o GUI primeiro.
- **Portal com serviços parados:** use os botões do card Serviços; o log fica em `/root/service-action.log`.
- **VNC não inicia:** falta `/root/.vnc/passwd` (ou `CYBOOK_VNC_PASS`); veja `/tmp/start-gui.log`.
- **WebDAV 401/403:** confira o formato do `webdav.htdigest` (realm deve ser exatamente `Cybook Share`), permissões `root:lighttpd 640` e dono de `/srv/share`.
- **Aparelho travou / reset:** desligue, remova o microSD e ligue para voltar ao firmware original. Não é necessário regravar a NAND.

## 7. Segurança

- Nunca faça commit de `cybook_key`, senhas, `NOTES.md`, configs de Wi-Fi/WebDAV/AdGuard/Tailscale ou dumps do aparelho; o `.gitignore` já bloqueia esses caminhos.
- Gere chaves e senhas próprias; não reutilize as de exemplo.
- O portal, AdGuard, WebDAV, VNC e SSH foram feitos para LAN/tailnet. Se for expor algo, use o Tailscale e mantenha o exit node desativado.
- Antes de publicar um fork, rode `git status --ignored` e revise o que está sendo versionado.
