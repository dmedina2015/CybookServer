# Health Dashboard portal

The **Health Dashboard** (`battery/battery-web.py`) is the web control panel served on port `8082` by the Cybook. It is a single-file Python 3 server (standard library only) plus a dark, responsive single-page UI.

- Local access: `http://<CYBOOK_IP>:8082`
- Remote access: `http://<CYBOOK_TAILSCALE_IP>:8082` through `tailscale serve` (TCP, tailnet-only)
- Main file on the card: `/root/battery-web.py`
- Log: `/tmp/battery-web.log`

## 1. Authentication and password

All routes except `/favicon.ico` require **HTTP Basic Auth**:

| Item | Value |
|---|---|
| Username | `admin` |
| Password file | `/root/portal-password.txt` on the Cybook (`chmod 600`) |
| Environment override | `CYBOOK_PORTAL_PASSWORD` (only when launching `battery-web.py` manually) |
| Local copy (ignored by git) | `portal-password.txt` in the repository root |

On first start the portal creates `/root/portal-password.txt` with a random password if the file does not exist. The repository and the SD image builder do **not** contain a password.

Read the password from a computer with SSH:

```bash
ssh root@<CYBOOK_IP> cat /root/portal-password.txt
```

Change it safely:

```bash
ssh root@<CYBOOK_IP>
printf '%s\n' 'NEW_PASSWORD' > /root/portal-password.txt
chmod 600 /root/portal-password.txt
```

Then click **Restart** on the **Health Dashboard** card in the portal (the page reloads by itself) or reboot the Cybook. Browsers cache Basic Auth credentials; if the old password keeps being sent, close and reopen the browser or use a private window.

The portal is meant for LAN/Tailscale use. For encrypted remote access, publish it only through Tailscale (`tailscale serve --bg --tcp=8082 tcp://127.0.0.1:8082`) and keep the exit node disabled.

## 2. Tabs and UI

### Dashboard

- Live cards: **Battery** (AXP209 voltage/current/health/USB), **Processing (CPU)** (load, frequency, temperature highlighted at ≥60 °C amber / ≥70 °C red), **Memory (RAM)**, **Storage** (swap + SD disk), **Network** (interface, IP, Wi-Fi SSID/channel/signal, RX/TX bitrate, on-demand speed test) and **System**.
- **Services** cards with contextual buttons:
  - Offline services show **Start**; online services show **Stop** and **Restart** (the Health Dashboard card only offers **Restart**).
  - Buttons are disabled while that service action is running and every action asks for confirmation in a modal.
  - **AdGuard Home** and **AdGuard DNS** are one card (`online :53/:3000`, `degraded` when only one port is up) because they share the same process.
- **Power ▾** in the header opens **Reboot** and **Shut down** (both always confirm; `system-action.sh` stops AdGuard with `SIGTERM`, flushes/syncs the SD card and reboots/powers off through the AXP209).
- **Pause / Resume** stops automatic refreshes. Default refresh interval is **4 s**; append `?refresh=N` (`1`–`60` seconds) to the URL to change it, e.g. `http://<CYBOOK_IP>:8082/?refresh=10`. Refreshing pauses automatically while the browser tab is hidden and resumes when it becomes visible.
- `/api/status` is cached server-side for 0.8 s so multiple open tabs share one collection cycle. The UI updates cards, services and process rows in place (no full DOM rebuild every tick).

### Processes

- htop-style table with filtering by name, user or PID.
- Click a column header (or focus it and press Enter/Space) to sort; the active column shows ▲/▼ and `aria-sort`.
- State legend: `R` running, `S` sleeping, `D` disk wait, `Z` zombie, `T` stopped.
- PID 1 and the portal process are marked **protected**.
- The **⋯** menu per process offers:
  - **Terminate (SIGTERM)** with confirmation modal.
  - **Force kill (SIGKILL)** with a danger modal that requires typing `KILL`.
- Row order is frozen while the pointer or keyboard focus is inside the list, so rows do not jump under the cursor during the 4 s refresh.
- On phones/small tablets each process becomes a card showing all columns and the action menu without horizontal scrolling.

### Shell

- The root shell (`/bin/sh -i` on a PTY) is **not opened until you press Connect or submit the first command**.
- The input shows `#` to reflect the root prompt. The page warns that it runs as root on the Cybook.
- Buttons: **Connect**, **Ctrl+C**, **Clear**, **Close**. Closing an active session asks for confirmation.
- Limitations enforced by the server: max **5** concurrent sessions (oldest closed when exceeded), sessions are closed after **15 minutes** of inactivity, and the UI output buffer is capped (~150 KB).
- Polling slows down while the Shell tab is hidden or inactive. After a session closes, typing a new command (or pressing Connect) opens a fresh one.

### Files

- Browser for the whole root filesystem except `/proc`, `/sys` and `/dev`.
- Navigation: **↑ Up**, editable path field, **Go**, **Refresh** and a clickable **breadcrumb**.
- **New folder** opens a modal; **Upload file** accepts multiple files and the card also supports drag-and-drop.
- Uploads report the real result: e.g. `Uploaded 2 of 3 · 1 failed` (a failure no longer shows “Upload complete”).
- File actions live in the **⋯** menu: Download (files) and Delete.
- **Protected paths:** deleting is blocked for:
  - anything directly at `/` (top-level files and directories);
  - `/proc`, `/sys`, `/dev`;
  - `/bin`, `/boot`, `/etc`, `/lib`, `/lib64`, `/opt`, `/sbin`, `/usr`, `/var` and everything below them.
  The rule is enforced in the backend, including symlink traversal; the UI hides Delete and shows `protected` for those entries.
- Deleting a **folder** requires typing its exact name in the confirmation modal; deleting a regular file uses a normal danger confirmation. Virtual/pseudo filesystems show `—` instead of 1970 timestamps and directories use inline SVG icons.

### History

- Reads `/root/resource-monitor.log` (a sample every 15 minutes, including rotations `.1`/`.2`). `health-monitor.py` records disk usage in each snapshot.
- Charts: **CPU**, **Memory (RAM)**, **Swap**, **Disk (SD)**, **Temperature (CPU)** and **Load (1 min avg)**, with alert thresholds and event annotations.
- Filters: **From** / **To** (`datetime-local`), **Apply filter**, **Full range**, **Reload data**. If From is later than To the values are visibly swapped and a toast explains it.
- **Export CSV** downloads the currently filtered series with columns `epoch,iso_time,cpu_pct,mem_pct,swap_pct,disk_pct,temp_c,load1` (also serves as an accessible alternative to the canvas charts).
- Hover/pointer/touch tooltips show values (plus memory/swap/disk extras) and nearby events.
- The event strip groups nearby markers into numbered clusters; the **Events and alerts** list below is keyboard-focusable and clicking an event highlights its vertical line in every chart.
- The loading state shows the animated mini-schnauzer spinner (minimum ~0.85 s so the animation is visible).
- Chart x-axis uses 2 ticks on narrow screens and 4 on wide screens to avoid overlapping labels.

### Clock and History timestamps

The Cybook has no RTC. `/init` runs `/root/sntp-sync.py` before AdGuard/stale-clock-sensitive services; it tries SNTP over UDP/123 and falls back to HTTP `Date` headers (`1.1.1.1:80`, Cloudflare 443 with certificate checks skipped because the clock may still be in 1970). A background loop runs `sntp-sync.py --quiet --once` every **5 minutes** to correct drift or a failed boot sync without writing success lines that History would read as reboot events.

`/root/sntp-sync.log` is also the source of reboot events in History; resource alert events are derived from thresholds in the samples. Run `/root/sntp-sync.py --once` to force a sync and check `/root/sntp-sync.log` if timestamps drift.

## 3. API and automation

All endpoints require the Basic Auth header. **Every POST** must include:

```text
X-Requested-With: cybook-portal
```

Requests without it are rejected with `403` (CSRF guard). JSON bodies are limited to 64 KiB (shell input 128 KiB). Read the password once and pass it with `-u`:

```bash
PW=$(ssh root@<CYBOOK_IP> cat /root/portal-password.txt)
BASE="http://<CYBOOK_IP>:8082"
AUTH="admin:$PW"

# Status snapshot (same JSON used by the Dashboard)
curl -s -u "$AUTH" "$BASE/api/status"

# History samples and events (optional ?from=&to= epoch seconds)
curl -s -u "$AUTH" "$BASE/api/history"

# List a directory
curl -s -u "$AUTH" "$BASE/api/files?path=/root"
```

POST example (restarting the portal itself; other services: `adguard`, `doom`, `vnc`, `webdav`, `ssh`, `tailscale`):

```bash
curl -s -u "$AUTH" \
  -H 'X-Requested-With: cybook-portal' \
  -H 'Content-Type: application/json' \
  -d '{"service":"portal","action":"restart","confirm":true}' \
  "$BASE/api/service/action"
```

### Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `/` | Portal HTML (`PAGE`); Basic Auth challenge if unauthenticated |
| GET | `/favicon.ico` | Returns `204` (also provided inline as a data URI) |
| GET | `/api`, `/api/status` | Full status JSON: battery, CPU, memory, storage, network, system, services, speed test, processes. Cached 0.8 s. |
| GET | `/api/battery` | Raw AXP209 battery JSON |
| GET | `/api/speedtest` | Last speed test state/result |
| GET | `/api/history` | Resource series + reboot/alert events; optional `from`, `to` epoch seconds |
| GET | `/api/files?path=DIR` | Directory listing incl. `deletable`, `mtime`, `mode`, `link` |
| GET | `/api/files/download?path=FILE` | Download a file (blocked in `/proc`, `/sys`, `/dev`) |
| GET | `/api/shell/output?id=ID&offset=N` | Incremental PTY output; `404` when session is gone |
| POST | `/api/speedtest` | Runs latency/download/upload test synchronously (up to ~6 s, single lock) |
| POST | `/api/service/action` | `{"service","action","confirm":true}`; actions depend on service; per-service lock |
| POST | `/api/system/action` | `{"action":"reboot"|"poweroff","confirm":true}`; `shutdown` is an alias |
| POST | `/api/kill` | `{"pid","signal":15|9}`; PID 1 and the portal PID are protected |
| POST | `/api/shell/open` | Creates a PTY session (max 5, 15 min idle) |
| POST | `/api/shell/input` | `{"id","data"}`; writes to the PTY |
| POST | `/api/shell/close` | `{"id"}`; closes the session |
| POST | `/api/files/mkdir` | `{"path","name"}`; `name` cannot contain `/` |
| POST | `/api/files/delete` | `{"path","confirm":true,"typed":...}`; protected paths return `403`; folders require `typed` equal to the folder name |
| POST | `/api/files/upload?path=DIR&name=FILE` | Raw request body is the file; written via temp `.part` then renamed |

Service actions:

| Service id | Name in UI | Allowed actions |
|---|---|---|
| `adguard` | AdGuard Home (DNS + UI) | `start`, `stop`, `restart` (stopping also stops DNS on `:53`) |
| `portal` | Health Dashboard | `restart` only (re-executes `/root/battery-web.py`) |
| `doom` | Doom Web | `start`, `stop`, `restart` |
| `vnc` | VNC Desktop | `start`, `stop`, `restart` |
| `webdav` | WebDAV (files) | `start`, `stop`, `restart` |
| `ssh` | SSH + SFTP (dropbear) | `start`, `stop`, `restart` |
| `tailscale` | Tailscale VPN | `start`, `stop`, `restart` |

### History events and thresholds

- Resource samples: `/root/resource-monitor.log` (every 15 min; rotations `.1`/`.2`). `health-monitor.py` adds `disk` usage and `temp_c`/`temp_sensors` to each snapshot.
- Reboot events: parsed from `/root/sntp-sync.log` successful sync lines.
- Alert thresholds: memory ≥85 % or available <25 MB (critical ≥92 %/<12 MB), swap ≥30 % or ≥100 MB (critical ≥60 %/250 MB), disk ≥85 % (critical ≥92 %), CPU ≥90 %, load ≥2.0, temperature ≥70 °C (critical ≥85 °C; the thermal zone trips passive at 85 °C and critical at 100 °C). Episodes of the same type within 1 h are grouped.
- Temperature is read from `/sys/class/thermal/thermal_zone*/temp` (`cpu-thermal` preferred) and `/sys/class/hwmon/hwmon*/temp*_input` (`sun4i_ts` SoC sensor): the 30-second health log stores `temp_c` plus all named sensors in `temp_sensors`, and the 15-minute resource log stores `temp_c`/`temp_sensors` for the History chart. Samples written before this field was added simply appear as gaps in the chart.
- History is lazy: `/api/history` is only fetched when the History tab opens or **Reload data** is clicked.

## 4. Logs and operational notes

| File | Purpose |
|---|---|
| `/tmp/battery-web.log` | Portal stdout/stderr (startup lines; disconnects may appear as tracebacks from `socketserver`) |
| `/root/service-action.log` | Service start/stop/restart results |
| `/root/system-action.log` | Reboot/poweroff requests |
| `/root/sntp-sync.log` | Clock sync results and History reboot events |
| `/root/health-monitor.log` | 30-second health samples (battery, CPU/SoC temperature, Wi-Fi, AdGuard, Tailscale) (rotated) |
| `/root/resource-monitor.log` | 15-minute resource samples incl. `temp_c` for History/temperature trend (rotated) |

Performance notes for the single-core A13: keep the default 4 s refresh (or use `?refresh=10`), leave the tab hidden/paused when not watching, and stop AdGuard/Tailscale before starting VNC if memory is tight. The portal's initial 1 s polling + full DOM recreation was replaced because it kept the portal process at high CPU while open.

## 5. Troubleshooting

- **Browser keeps asking for password / 401:** user must be `admin`; password is `/root/portal-password.txt`. After changing the file, restart the portal or reboot. Browsers cache Basic Auth per origin; reopen the browser if needed.
- **Direct API POST returns 403:** include `X-Requested-With: cybook-portal`; without it the CSRF guard rejects the request.
- **403 deleting a file/folder:** top-level entries and `/bin`, `/boot`, `/etc`, `/lib`, `/lib64`, `/opt`, `/proc`, `/sbin`, `/sys`, `/usr`, `/var`, `/dev` are protected by design. Use Shell/SSH for system maintenance.
- **Folder delete rejected (`type the folder name to confirm`):** send `"typed":"<folder-name>"` in the JSON body (the UI does this automatically).
- **Service button does nothing / 409:** another action for that service is in progress; wait and retry.
- **History timestamps wrong:** check `/root/sntp-sync.log` and run `/root/sntp-sync.py --once`; the quiet periodic re-sync runs every 5 minutes from `/init`.
- **AdGuard Home card shows `degraded`:** the UI port (`:3000`) and DNS (`:53` TCP/UDP) do not agree; allow 25–40 s after a restart and check `/tmp/adguard.log` / `/root/service-action.log`.
- **Forgot password:** as root on the Cybook overwrite `/root/portal-password.txt` with a new password (`chmod 600`) and restart the portal.
- **No screenshots/CSV on this device:** History CSV is generated in the browser; keep at least one sample in the selected range (otherwise the button shows a toast).
