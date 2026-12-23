# Cybook Muse / Saraiva Lev — servidor Linux no microSD

Conjunto de scripts e portal para transformar o e-reader **Bookeen Cybook Muse (Saraiva Lev)** — Allwinner A13/sun5i, 256 MB de RAM — em um servidor Linux persistente rodando do microSD, **sem escrever na NAND**.

## Componentes

- `battery/` — leitura da bateria via AXP209 (`battery.py`) e portal web de saúde/serviços em Python puro (`battery-web.py`): abas Painel, Processos, Shell, Arquivos e Histórico (gráficos, eventos e filtros), botões de iniciar/parar/reiniciar serviços e teste de velocidade.
- `health-monitor.py` — monitor persistente: saúde/bateria/Wi-Fi/AdGuard/Tailscale a cada 30 s e snapshots de CPU, carga, memória, swap e disco a cada 15 min, com rotação.
- `sntp-sync.py` — sincronização de relógio via SNTP (a placa não tem RTC).
- `system-action.sh` — reboot/desligamento seguro (encerra o AdGuard antes e desliga pelo AXP209).
- `sdroot/init` — `/init` do rootfs no microSD (rede, Wi-Fi, SNTP, Tailscale, AdGuard, portal, health-monitor, WebDAV e console USB).
- `gui/` — desktop XFCE leve sob demanda via Xvfb + x11vnc, com scripts e configurações.
- `doom/` — scripts e build web do Doom (doomgeneric).
- `usbhost/` — fontes de Device Tree (DTS) usadas nos testes de USB host/OTG.
- `fel-boot-linux.sh`, `usbexec.py`, `motd`, `fel-uEnv.txt` — utilitários de boot via FEL, console serial USB e mensagem de login.

## O que não é versionado

O `.gitignore` exclui:

- chaves SSH, senhas, arquivos `.env`, configurações de WireGuard/DDNS/WebDAV/AdGuard e o rootfs montado em `sdroot/` (exceto `sdroot/init`);
- configurações pessoais de rede (SSID/senha do Wi-Fi ficam em `/etc/wpa_supplicant.conf` no aparelho, fora do repo);
- notas pessoais, logs, capturas de tela e imagens;
- firmware proprietário, dumps da NAND, árvores de kernel/U-Boot/rootfs e binários de build;
- backups `*.bak` / `*.pre-*`.

## Configuração ao instalar em outro aparelho

1. Copie `sdroot/init` para o `/init` do seu rootfs no microSD e ajuste as variáveis no topo do script conforme a sua rede (`CYBOOK_IP`, `CYBOOK_NETMASK`, `CYBOOK_GW`, `CYBOOK_HOSTNAME`, opcionalmente `CYBOOK_NOTIFY_HOST`).
2. Configure Wi-Fi em `/etc/wpa_supplicant.conf` e as chaves SSH em `/root/.ssh/authorized_keys` (não incluídas aqui).
3. Para o VNC, crie `/root/.vnc/passwd` com `x11vnc -storepasswd <senha> /root/.vnc/passwd` ou exporte `CYBOOK_VNC_PASS` ao chamar `start-gui.sh`.
4. Para o script de filtros do AdGuard (`adguard/import_filters.py`), exporte `AGH_PASS` (e opcionalmente `AGH_USER`, `AGH_URL`).
5. Coloque o portal em `/root/battery-web.py` junto com `battery/battery.py`; instale `health-monitor.py`, `sntp-sync.py`, `system-action.sh`, `gui/`, `doom/` em `/root/` conforme o `/init`.
6. O kernel/DTB, initramfs, U-Boot e firmware do aparelho devem ser obtidos/compilados à parte.

## Aviso

Os serviços foram pensados para uso em LAN e/ou tailnet (Tailscale). Não exponha o portal, AdGuard, WebDAV, VNC ou SSH diretamente na internet. Revise portas, senhas e permissões antes de usar.
