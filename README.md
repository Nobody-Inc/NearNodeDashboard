# Near Node Dashboard

A local dashboard for the server that runs your NEAR validator (`neard`). It records system and NEAR node metrics in SQLite and shows each one as a chart with its current value, average, min, max and per-hour trend.

![Near Node Dashboard overview](docs/screenshots/overview.png)

## Install (on the validator host)

Requirements: Linux with systemd, git and Python 3.9+ (Ubuntu 22.04+ and Debian 11+ have Python and systemd). Replace `USER` with your login on the server and `NODE` with its address.

**1. Get the code** (on the server):

```bash
sudo apt install -y git        # if git isn't installed yet
git clone https://github.com/Nobody-Inc/NearNodeDashboard.git ~/near-node-dashboard
```

**2. Run the installer:**

```bash
cd ~/near-node-dashboard
sudo ./install.sh --dry-run    # optional: shows exactly what it will do
sudo ./install.sh
```

The installer:
- creates a system user `nearnode` with no login shell, and adds it to the `systemd-journal` group so it can read neard's log (and nothing broader);
- copies the dashboard to `/opt/NearNodeDashboard` and installs its Python dependencies in a private virtualenv. The code is owned by root and read-only for the service; `nearnode` can only write to `/opt/NearNodeDashboard/data` (database and settings);
- finds neard's systemd service and sets it as both the log source and a startup dependency;
- writes default settings to `/opt/NearNodeDashboard/data/config.json` with **settings locked** (`"read_only": true`). To change settings from the web page you must set `"read_only": false` there yourself and restart the service (see *Access and security*);
- installs, enables and starts the `near-node-dashboard` service, listening on port 8787 on all of the server's IPv4 addresses, then checks that it answers.

**3. Open it** in a browser at `http://NODE:8787` (the installer prints the exact addresses). Then **restrict who can reach it**: see *Access and security* below.

**Options:** `--user NAME`, `--dir PATH`, `--port N`, `--neard-unit NAME` (if neard's service isn't detected) and `--listen ADDR` (`0.0.0.0` all IPv4, the default; `::` IPv4 and IPv6; `127.0.0.1` this server only).

**Upgrade:** pull the latest code and run the installer again. Your settings (`config.json`) and data are kept.

```bash
cd ~/near-node-dashboard
git pull
sudo ./install.sh
```

**Uninstall:** `sudo ./install.sh --uninstall` removes the service. Add `--purge` to also delete `/opt/NearNodeDashboard` (settings and data) and the `nearnode` user.

**Notes**
- The default settings expect neard's RPC at `http://127.0.0.1:3030`. Change it in **Settings** if yours differs.
- The `nearnode` user has no sudo rights, and the dashboard never tries sudo unless you turn on `firewall_check_sudo`. So the firewall check relies on seeing inbound peer connections, which works without root.
- Settings are saved in `/opt/NearNodeDashboard/data/config.json`. Older installs kept them in `/opt/NearNodeDashboard/config.json`; the installer moves them automatically.
- If neard logs to a file under `/var/log` that's only readable by the `adm` group, add the service user to it yourself (`sudo usermod -aG adm nearnode`). The installer doesn't, because `adm` can read every system log, auth logs included.
- Clone the repository somewhere other than `/opt/NearNodeDashboard` (e.g. `~/near-node-dashboard`). The installer replaces everything in the install folder except `data/` on each run.
- Service logs: `journalctl -u near-node-dashboard -f`.

### Access and security

The dashboard has **no login**. Anyone who can reach its port can view it, and, once you unlock the settings, change them, including the RPC URL and the log file it reads. So limit who can connect:

- **Allow only your IP** with the server's firewall. With ufw:
  ```bash
  sudo ufw allow from YOUR_IP to any port 8787 proto tcp
  ```
  Cloud servers also have a provider firewall (security group). Don't open 8787 to the whole internet there either.
- **Or keep it private:** reinstall with `sudo ./install.sh --listen 127.0.0.1` and reach it through an SSH tunnel: `ssh -L 8787:127.0.0.1:8787 USER@NODE`, then open <http://localhost:8787>.

Requests must address the server by IP, `localhost` or its own hostname. This blocks DNS-rebinding attacks. To use a DNS name, add `--allow-host your.name` to the service's `ExecStart` line.

**Settings are read-only by default.** Out of the box nothing can be changed from the page: the Settings dialog is view-only and a warning explains how to unlock it. To change settings from the page, set `"read_only": false` in
`/opt/NearNodeDashboard/data/config.json` and run `sudo systemctl restart near-node-dashboard`. Set it back to `true` (and restart) to lock them again. The installer prints which mode a server is in.

Upgrading from a version before read-only became the default: if your `config.json` has no `"read_only"` line (settings were never saved from the page), the dashboard is now read-only. Add `"read_only": false` to keep editing from the page.

### Central monitoring (optional exporter)

To feed several nodes into a central system, install the optional second service, the **exporter**:

```bash
sudo ./install.sh --with-exporter      # options: --exporter-port 9787 --exporter-listen 0.0.0.0
```

It reads the dashboard's local API on a schedule (every collection interval by default, min 15 s) and republishes one read-only snapshot on port 9787:

| Endpoint | What it is |
|---|---|
| `/metrics` | Prometheus text format: system, node, validator, peer, log and host-check metrics, all labelled with `node` and `chain` |
| `/api/v1/snapshot` | The same data as JSON |
| `/` | Status page with **last updated** and a live **time to next update** countdown |
| `/healthz` | `200` when the last read of the dashboard succeeded, `503` otherwise (no token needed) |

Every response except `/healthz` requires the access token the installer generates, sent as `Authorization: Bearer <token>`, or `?token=<token>` in a browser. The installer prints the token at the end; to show it again, run `sudo cat /opt/NearNodeDashboard/data/exporter.token`. Allow only your central server through the firewall, e.g. `sudo ufw allow from CENTRAL_IP to any port 9787 proto tcp`.

Example Prometheus job:

```yaml
- job_name: near-node
  scrape_interval: 60s
  authorization:
    credentials: "<token>"
  static_configs:
    - targets: ["NODE:9787"]
```

`near_node_exporter_last_update_timestamp_seconds` and `near_node_exporter_next_update_timestamp_seconds` show how fresh the data is, so you can alert on stale data. Per-peer ping series are off by default (one series per peer); add `--per-peer` to the exporter's `ExecStart` line to enable them. Re-running the installer keeps the exporter; `--without-exporter` removes it.

If you run `exporter.py` yourself without `--token-file`, it only answers requests addressed to an IP address, `localhost` or this machine's hostname, as the dashboard does. This blocks DNS-rebinding attacks. To scrape it by another DNS name, add `--allow-host that.name`. With a token (which the installer always sets up), any name works.

### Which version is installed

The page footer shows the release and the git commit the dashboard was installed from, e.g. `v1.1.0 · d7a37cc (2026-11-08)`. The commit links to GitHub, so you can compare it with the latest there. The exporter publishes the same as `near_node_dashboard_info`.

The version comes from the latest release tag (`vX.Y.Z`) the installed commit descends from. A build made after the latest tag shows how far past it is, e.g. `v1.1.0+3` means three commits after v1.1.0. With no tags (or no git), it falls back to `APP_VERSION` in `dashboard/core/version.py`.

**Making a release:** tag the commit and push the tag. Servers pick it up on their next `git pull && sudo ./install.sh` (`git pull` fetches new tags automatically).

```bash
git tag -a v1.2.0 -m "v1.2.0"
git push origin v1.2.0
```

### Running it on your own computer instead

```bash
git clone https://github.com/Nobody-Inc/NearNodeDashboard.git
cd NearNodeDashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py            # http://127.0.0.1:8787 (add --host 127.0.0.1 to keep it local)
```

Settings are stored in `config.json` (created on first run). You can change them from the **Settings** button on the page or by editing the file. Changes made on the page apply right away; edits to the file take effect after a restart.

## Screenshots

*The screenshots use demo data: made-up pool names and documentation-only IP addresses.*

**NEAR node:** startup host checks, sync status, service log warnings and errors, block rate, lag, peers and P2P traffic.

![NEAR node section](docs/screenshots/node.png)

**Validator:** block, chunk and endorsement production, stake vs seat price, epoch progress, and the other validators on your shard.

![Validator section](docs/screenshots/validator.png)

**Peers:** each peer's validator stats, connection time, ping, jitter, packet loss and a trend line.

![Peers table](docs/screenshots/peers.png)

**Settings:** what to collect, how often, the RPC endpoint, the log source and more.

![Settings dialog](docs/screenshots/settings.png)

## What it collects

| Group | Metrics |
|---|---|
| System | CPU % (whole machine and the `neard` process), load average, memory used and `neard` RSS, swap, disk usage on `disk_path` (with an estimate of when the disk will be full), disk read/write throughput, host network in/out |
| NEAR node (`/status`, `/network_info`) | block height, blocks/sec, block lag (time since the node's latest block), sync state, active peers, P2P traffic, RPC latency, version and protocol |
| Validator (`validators` JSON-RPC) | status (active, joining, proposal pending, not in set, kicked out with reason), stake, rank, seat price, blocks/chunks/endorsements produced vs expected this epoch, epoch progress and blocks remaining |
| neard internals (`/metrics`) | chunk endorsements received and the share rejected, state witness network round trip (p90/avg) and validation time, witness validation failures, finality lag, tier-1 (validator) and tier-2 peer connections, quality of the blocks you produce (endorsed stake, excluded chunks), block processing and chunk production time, RocksDB compaction backlog and size, protocol version support and upgrade voting |

neard's own metrics are read from its Prometheus endpoint (`<rpc_url>/metrics`) every `metrics_interval_seconds` (60 s; 1s mode doesn't change it). On mainnet the endpoint returns about 3 MB, which is nothing for a dashboard on the node but adds up if it reads a remote node, so lengthen the interval there. They raise alerts for witness validation failures, endorsements being rejected, finality lagging, losing all tier-1 connections, a database compaction backlog, and protocol upgrades (critical when the next epoch needs a protocol this neard doesn't support; a warning when stake starts voting for one).

**Peers that join before a slowdown.** Each time a peer connects, the dashboard waits `peer_impact_window_minutes` (15) and compares the node's performance in that window with the half hour before the join. It checks missed blocks/chunks/endorsements, block lag, RPC latency, rejected chunk endorsements, state witness round trip, block processing time, finality lag and median peer ping. A signal counts only if it got clearly worse (both by an amount and by a ratio), wasn't already getting worse in the 5 minutes before the join, and the peer stayed for at least half the window. Flagged joins are listed under **Peers → Joined before a slowdown**, and the peer gets a ⚠ tag in the peers table. This shows timing, not cause, so two things make it stronger:
- If 3 or more other peers joined within 2 minutes, the incident is marked *timing unclear* and never alerts by itself.
- When a flagged peer leaves, the same signal is checked again after it's gone, and the incident shows whether the node *recovered*.

A warning alert fires for a peer that is connected now and either came before a slowdown twice in 24 hours, or the node recovered after it left a previous time. A single clear incident in the last hour is an info alert. The neard-metrics signals need at least 3 `/metrics` reads in the window, so keep `metrics_interval_seconds` at or below a third of it.

**Disconnecting a peer (optional).** neard can't disconnect or ban a peer through its RPC, and its `network.blacklist` needs a restart. So the dashboard can block a peer in the **host firewall** instead, without touching neard. A **Block** button on a peer (in the peers table and in *Joined before a slowdown*) adds its IP to an nftables set owned by the dashboard (`table inet near_dashboard`; no other rules are touched) and closes its connection. The block expires by itself after `peer_block_hours` (6). *Peers → Blocked peers* lists current blocks, with **Unblock**. After a block, the incident records whether the node got better once the peer was gone. It's off by default; to turn it on:

1. Re-run the installer with `--with-peer-blocking` (needs `nftables`). This installs a small root-owned helper at `/usr/local/sbin/near-dashboard-peer-block` that can only block or unblock one validated IP at a time, plus one sudoers rule (`/etc/sudoers.d/near-node-dashboard`) letting the service user run exactly that helper. `--without-peer-blocking` (or `--uninstall`) removes both, along with the firewall table.
2. Set `"peer_block_enabled": true` in `config.json` and restart the dashboard. The web page can't turn this on.

Limits:
- It only works when the dashboard runs on the neard host.
- At most 5 peers can be blocked at once.
- A block is refused if it would leave fewer than 10 active peers.
- Blocks must be at least 10 s apart.
- Blocking an IP blocks every peer on that IP.
- A reboot clears all blocks.
- Each action is written to the service log.
- The dashboard has no login, so once this is on, anyone who can reach its port can block peers within these limits. Restrict the port with a firewall.

Every chart marks the start of each new epoch in the selected range with a dashed vertical line labelled with the epoch number, so you can see whether a change lines up with an epoch boundary.

## Host health: USE, RED and alerts

The **System** section is organised by the USE method (Utilization, Saturation, Errors), with a one-line U · S · E summary per resource:

| Resource | Utilization | Saturation | Errors |
|---|---|---|---|
| CPU | user / system / iowait / steal % | load per core, run queue, context switches | — |
| Memory | used vs available | swap use, swap-in/out rate | OOM kills |
| Disk | space and inodes per filesystem, busy % | I/O latency (await), queue depth, IOPS | SMART health |
| Network | bandwidth vs link speed | TCP retransmits, connection states (ESTABLISHED, TIME_WAIT…) | packet errors and drops |

The **Health & security** section covers uptime and unexpected reboots, processes and zombies, open file handles, clock drift (NTP), temperatures, fans and power supplies, DNS resolution time, failed SSH logins, system log error/warning rates and pending security updates.

**Gateway and DNS servers** are tested every minute: the default gateway (IPv4 and IPv6) is pinged, and every DNS server in `/etc/resolv.conf` (plus systemd-resolved's upstream servers) gets a real DNS query for `dns_check_host`, sent straight to it, so a dead server can't hide behind a working one. Each appears as a row in the health table, and gateway ping and DNS server answer time are charted under Network. When one fails, the dashboard runs **mtr** to it (at most every 10 minutes per target) and shows the trace under *Network traces* for 6 hours, so you can see where packets stop. Install it with `sudo apt install mtr-tiny`. Alerts fire when the gateway stops answering or keeps losing pings, or when one or all DNS servers stop answering, sustained for 3 minutes.

On a **virtual machine or container** (detected at startup with `systemd-detect-virt`, the CPU's hypervisor flag or the DMI product name), the hardware checks are skipped: SMART, temperatures, fans and power supplies (IPMI) aren't visible from inside a VM. The health table shows a *Virtualization* row saying which was detected, and the exporter publishes it as `near_node_system_virtualized`.

The **NEAR node** section starts with RED tiles for neard: **Rate** (blocks/s), **Errors** (missed blocks/chunks/endorsements, RPC failures) and **Duration** (block lag, RPC latency).

**Alerts** (top of the page, and as `near_node_alert` in the exporter) fire on symptoms you'd notice, using sustained windows so a single spike doesn't trigger them:
- the node unreachable, syncing or falling behind;
- missed blocks or chunks, or not in the next epoch;
- slow RPC or very few peers;
- neard logging errors;
- a connected peer that keeps joining right before the node slows down;
- a filesystem 85%/90% full (space or inodes);
- high disk latency, OOM kills, swapping, almost no memory left;
- high TCP retransmits or packet errors;
- high CPU steal or iowait, or CPU saturated for 10 minutes;
- file handles running out, hot hardware, a failing drive, PSU or fan;
- the clock not NTP-synced or drifting;
- DNS failing, the default gateway not answering or losing pings, a DNS server not answering;
- an unexpected last reboot;
- many failed logins;
- pending security updates (info).

Cheap metrics are sampled with every collection; slower checks run on their own schedule (DNS, gateway and DNS servers every minute; clock, logins, log rates and IPMI every 5 minutes; SMART and updates every 6 hours), so 1s mode doesn't hammer them. Most of these are Linux-only and show "—" elsewhere. Optional extras (physical servers only):
- **SMART:** `sudo apt install smartmontools`. Reading drives needs root, so either run as root or give the service user passwordless sudo for `smartctl` and turn on `health_checks_sudo`.
- **Power supplies and fans:** `ipmitool` on servers with a BMC (same root/sudo note).
- **Route traces on gateway/DNS failures:** `sudo apt install mtr-tiny` (any server, VM or physical).
- **Unexpected-reboot detection:** a persistent journal (`sudo mkdir -p /var/log/journal`).

## Configuration (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `modules` | `["system", "near"]` | Which modules run (see [Modules](#modules)). `["system"]` makes it a plain server monitor with no NEAR calls; `["near"]` skips host statistics. Can only be set in `config.json`, and takes effect when the dashboard restarts |
| `interval_seconds` | `60` | How often samples are collected |
| `fast_mode` | `false` | Collect every second, overriding `interval_seconds` (the **1s mode** toggle) |
| `retention_hours` | `24` | Samples older than this are deleted |
| `rpc_url` | `http://127.0.0.1:3030` | Endpoint for `/status`, `/network_info` and JSON-RPC. Use your own node to see its peers and sync state; a public NEAR RPC endpoint also works |
| `validators_rpc_url` | *(blank = `rpc_url`)* | A separate endpoint for the large `validators` call |
| `validators_interval_seconds` | `120` | How often `validators` is queried (~400 KB on mainnet). It runs in the background, so a slow call doesn't hold up 1s sampling |
| `validator_account_id` | *(blank)* | The pool account to track (`<pool>.poolv1.near`). If blank, the server uses the `validator_account_id` that your node reports |
| `disk_path` | `/` | The mount whose usage is tracked. Set it to the mount that holds `~/.near` |
| `process_name` | `neard` | The process whose CPU and memory are tracked |
| `collect_system` / `collect_node` / `collect_validator` / `collect_peers` | `true` | Turn data collection on or off for each section (also under **Settings → Data collection**). When off, that section's sampling stops, along with any RPC calls only it needs. Existing data is kept until retention deletes it. `collect_validator` also feeds the shard table; `collect_peers` covers peer tracking, churn and pings |
| `collect_logs` | `true` | Collect WARN / ERROR lines from the neard service log |
| `log_source` | `journald` | `journald` reads `journalctl -u <log_unit>`; `file` follows `log_file` (plain neard output or Docker json-file logs), and handles log rotation |
| `log_unit` / `log_file` | `neard` / *(blank)* | The systemd unit or the log file path. From the web page, `log_file` must be a `.log` file (or rotated `.log.N`) under `/var/log`, `/var/lib/docker/containers`, `/home`, `/srv`, `/opt`, `/data` or `/mnt`, with symlinks resolved; any other path can be set in `config.json` on the server |
| `log_poll_seconds` | `10` | How often to check the log for new lines |
| `p2p_port` | `24567` | neard's P2P port (`network.addr` in `~/.near/config.json`), checked for inbound access at startup |
| `firewall_check_sudo` | `false` | Read firewall rules with `sudo -n` when not root. Only enable it if the service user has passwordless sudo for `ufw`/`iptables`/`nft`/`firewall-cmd`; otherwise each attempt is logged as a failed sudo authentication |
| `collect_metrics` | `true` | Read neard's `/metrics` (the *neard internals* charts, the endorsement/witness/block-production charts in the Validator section, and their alerts) |
| `metrics_url` | *(blank = `rpc_url` + `/metrics`)* | neard's Prometheus endpoint, if it's served elsewhere |
| `metrics_interval_seconds` | `60` | How often `/metrics` is read (15–3600). Not affected by 1s mode |
| `read_only` | `true` | Lock the settings: when `true` (the default), nothing can be changed from the web page (the Settings dialog becomes view-only and 1s mode is locked), and the page shows a warning. It can only be set by editing `config.json` on the server, and takes effect when the dashboard restarts |
| `collect_health` | `true` | Run the slower health and security checks (DNS, clock, failed logins, system log rates, SMART, updates, IPMI) |
| `dns_check_host` | `near.org` | Hostname resolved every minute to measure DNS time, and asked of each DNS server in the gateway/DNS server test |
| `mtr_on_failure` | `true` | When the gateway or a DNS server fails its test, trace the route to it with `mtr` (at most every 10 minutes per target; needs the `mtr` or `mtr-tiny` package) |
| `health_checks_sudo` | `false` | Use `sudo -n` for SMART and IPMI checks. Only enable with passwordless sudo for `smartctl`/`ipmitool`; otherwise each attempt is logged as a failed sudo login |
| `ping_enabled` | `true` | Ping every active peer once per round |
| `ping_method` | `icmp` | `icmp` uses the system `ping` command. `tcp` times a TCP connection to the peer's NEAR port (24567), which works when a peer blocks ICMP |
| `ping_interval_seconds` | `60` | Seconds between ping rounds. 1s mode doesn't change this |
| `ping_timeout_ms` | `2000` | How long to wait before counting a ping as lost |
| `peer_impact_enabled` | `true` | Flag peers whose connection is followed by the node getting slower (needs `collect_peers`; see [What it collects](#what-it-collects)) |
| `peer_impact_window_minutes` | `15` | How long after each join to watch, compared with the half hour before it (5–120) |
| `peer_block_enabled` | `false` | Show **Block** buttons that disconnect a peer and block its IP in the host firewall. Needs `install.sh --with-peer-blocking`. Can only be set in `config.json` |
| `peer_block_hours` | `6` | How long a block lasts before it expires by itself (1–168) |

Command-line options: `--host` (bind address, default `0.0.0.0`; `::` for IPv4+IPv6; `127.0.0.1` for local only), `--port`, `--config`, and `--allow-host NAME` (repeatable).

The server only answers requests addressed to `localhost`, this machine's hostname, or an IP address; this blocks DNS-rebinding attacks. If you reach the dashboard by another name, such as a DNS name, a reverse proxy or an SSH config alias, start it with `--allow-host that.name`; otherwise you'll get `403 Host not allowed`.

## Modules

The dashboard is a small core plus modules. Each module brings its own settings, database tables, collectors, API endpoints, alert rules and part of the page; the `modules` key in `config.json` picks which ones run. The page hides the sections and settings of modules that aren't running, and the exporter leaves out their metrics.

| Module | What it covers | Endpoints |
|---|---|---|
| `system` | Host statistics (CPU, memory, disk, network, the USE metrics), the slower health and security checks, and their alerts | `/api/health` |
| `near` | The NEAR node, validator, peers and peer pings, the neard service log, same-shard validators, epoch markers, the startup host checks (sysctl, P2P firewall), and their alerts | `/api/peers`, `/api/logs`, `/api/shard` |

The core serves `/api/config`, `/api/latest`, `/api/metrics` and `/api/alerts`, merging in what each module provides.

```
server.py                    entry point (python3 server.py ...)
exporter.py                  optional exporter service
dashboard/core/              settings, SQLite storage, collection loop, alert engine, HTTP API
  module.py                  the Module base class: the contract a module implements
  app.py                     loads the enabled modules and starts everything
dashboard/modules/system/    stats.py (collectors), checks.py (health checks), __init__.py (module)
dashboard/modules/near/      collector.py, pinger.py, logs.py, hostchecks.py, __init__.py (module)
static/index.html            page layout
static/js/core.js            charts, header, alerts, polling, settings, and the page-module registry
static/js/system.js          the system module's charts and health tables
static/js/near.js            the near module's charts, tables and header tiles
static/js/start.js           starts the page
```

**Adding a module:**
1. Create `dashboard/modules/<name>/__init__.py` with a `Module` subclass and `MODULE = YourModule`.
2. Declare its `settings`, its time-series tables in `series`, and any other `schema` or `retention` statements.
3. Implement whichever of `start`, `latest`, `metrics`, `routes`, `alerts` and `describe` it needs (see `dashboard/core/module.py`).
4. Add its name to `AVAILABLE_MODULES` in `dashboard/core/app.py`.
5. For the page, add a `static/js/<name>.js` that calls `registerModule({...})` (the fields are described in `core.js`), include it in `index.html` before `start.js`, and mark its sections and settings with `data-module="<name>"`.

## Notes

- In 1s mode the server calls `/status` every second and `/network_info` every 10 seconds. Public RPCs will rate-limit that (HTTP 429), so use 1s mode against your own node.
- At 1s sampling, 24 hours is about 86k rows per table, which SQLite handles easily. The API averages samples into time buckets, so a chart never draws more than about 600 points.
- The seat price shown is the lowest stake in the current active set.
- `install.sh` sets the dashboard (and, with `--with-exporter`, the exporter) up as systemd services. `near-node-dashboard.service` is an example unit file if you'd rather do it by hand.
- Peers that disconnect stay in the table, dimmed and marked "left Xm ago", for the selected time range, along with their last ping stats. Join and leave events are recorded in `peer_events` and shown in the **Peer churn** chart.
- Public RPC URLs are usually load-balanced across several nodes, so each request may reach a different node. The page detects this (the node key in `/status` changes) and shows a warning, because the peers, churn, peer ping and sync stats would then mix data from several nodes. Point `rpc_url` at a single node for accurate peer data.
- **neard version & protocol**: the network protocol version and the newest protocol your binary supports are charted on every sample. Each change of version, build or protocol is logged in `version_history`, which is never pruned.
- **Validators on your shard** appears when the node is an active validator, either from `validator_account_id` or detected from `/status`. It lists the chunk producers assigned to your shard this epoch, with their chunk and endorsement figures for that shard, and their ping if they're one of your peers. **Include endorsers** adds every validator that endorses the shard, which on mainnet is nearly all of them.
- Click a section header to collapse or expand it. Collapsed sections are remembered per browser.
- **Service log** (NEAR node section): WARN, ERROR and panic lines from neard, as a chart per time bucket and a searchable table. **Group repeats** treats lines as the same message when they differ only by numbers, hashes or IPs. Reading the journal requires the stats server's user to be in the `systemd-journal` (or `adm`) group; the panel shows a warning when it can't read the journal.
- **Host checks** (top of the NEAR node section) run once each time the dashboard starts:
  - **Kernel network settings:** `net.core.rmem_max`/`wmem_max` (8388608), `net.ipv4.tcp_rmem`/`tcp_wmem` (`4096 87380|16384 8388608`) and `net.ipv4.tcp_slow_start_after_idle` (0). Each is checked live (from `/proc/sys`) and in the files applied at boot, following systemd-sysctl order: `/etc`, `/run` and `/usr/lib` `sysctl.d` directories in file-name order, with `/etc/sysctl.conf` as `99-sysctl.conf` when it's linked there. A value that would reset or be overridden on reboot is flagged. Larger buffer maximums also pass. Linux only.
  - **Inbound firewall on `p2p_port`:** passes if remote peers are connected *to* that port, which shows traffic gets through every firewall in the path. Otherwise it reads ufw, firewalld, nftables and iptables rules where it can (as root, or with `sudo -n` if `firewall_check_sudo` is on).
  - **Remote node:** if neard isn't running on the dashboard machine and `rpc_url` points at another host, the local results are shown but not counted. Instead it opens a TCP connection to the node's P2P port, which is a real test from outside. A connection over a private (LAN/VPC) address is a warning, because it doesn't prove internet access.
  - **At boot:** if neard should be on this machine but isn't up yet, the checks wait up to 2 minutes for it.
  - Restart the dashboard to run the checks again.
