<p align="center"><img src="assets/jadock-logo.jpeg" alt="Jadock: Mini Docker Admin / Idle Optimizer" width="520"></p>

# Jadock

One small container that gives you **a web page to start/stop any Docker container on the
local host** and **a controller that stops idle containers automatically** (you tick the **Auto-stop** checkbox per
container), with a **learning function** that tightens the idle thresholds from observed
behaviour.

For laptops and small home servers running plain Docker / Compose. Not for Swarm or Kubernetes.

> **MVP warning:** no authentication, raw `docker.sock`, plain HTTP. Read [Accepted MVP risks](#accepted-mvp-risks).

## Quick start (install or update)

Everything ships as **one zip** containing the whole project, including the files that did not
change. The same two commands install it the first time and update it later:

```bash
cd ~/GitHub                                   # the folder that CONTAINS (or will contain) jadock/
unzip -o ~/Downloads/jadock-0.3.0.zip         # overwrites the project files in jadock/
bash jadock/redeploy.sh                       # rebuilds and replaces the containers
```

`redeploy.sh` fixes file permissions, detects the Docker socket group (`DOCKER_GID`), removes the
old containers, rebuilds the image, starts everything and prints the running version. Your data
(the `jadock-data` volume) is kept. Add `--no-cache` to force a full rebuild:
`bash jadock/redeploy.sh --no-cache`.

Then browse to <http://127.0.0.1:8080>. The page footer and `GET /healthz` show the running
version, so you can always tell which build you are looking at.

Prefer to do it by hand? `export DOCKER_GID=$(stat -c '%g' /var/run/docker.sock)` (Docker Desktop:
`DOCKER_GID=0`) and `docker compose up -d --build --force-recreate`.

The Compose file also starts `jadock-demo-web` (nginx, 2-minute idle window). Tick its **Auto-stop** checkbox on the page to try it.
**Jadock starts in dry-run mode**: the controller only logs what it *would* stop
(`docker logs -f jadock`). When you are happy with the log, set `JADOCK_DRY_RUN=false`:

```bash
JADOCK_DRY_RUN=false docker compose up -d
```

Multi-arch image: `docker buildx build --platform linux/amd64,linux/arm64 -t jadock:0.3.0 .`

## Web page

A Headlamp-style console in the colours of the Jadock logo (near-black navy, mint, cyan):

* **Auto-stop column:** right after Status, a **checkbox per container** switches auto-stop on or off (cards show it as a labelled checkbox). See [Auto-stop checkbox](#auto-stop-checkbox).
* **Sidebar:** logo and the containers views **All / Running / Stopped / Auto-stop**, each with a live count.
* **Top bar:** page title, a **filter box** (name or image), the **Cards / List** switch and a
  **dark / light** theme toggle. Cards, list and theme are remembered in your browser; dark is the default.
* Lists **all** containers (running or not) with name, image and state. **Running containers come first,
  then the stopped ones; each group is in alphanumeric order** (case-insensitive, numbers in natural order: `web2` before `web10`).
* `running` = **UP** (mint dot, button **Stop**). Anything else (exited, created, paused,
  restarting, dead, ...) = **DOWN** (red dot, button **Start**).
* **Open links:** a running container that publishes ports shows an **Open :8081** chip (one per
  published TCP port) that opens the app in a new tab. See [Open links](#open-links).
* The button is disabled while its request is in flight. The list refreshes every 3 s.
* A Docker error is shown in a pop-up with Docker's own message (e.g. "port is already allocated").
* Jadock never stops itself: its own row is shown with a disabled button. It does show its **own Open link**, so the main URL is always one click away, even though Jadock is protected.
* Manual **Stop is immediate** (`timeout=0`, i.e. SIGKILL right away) because it is a user action.
  The controller always stops gracefully.
* **Container pop-up:** click a container's name to see its details, its last measured values and the delete section. See [Container pop-up](#container-pop-up-measures-and-deletion).
* **Settings:** the gear button (right of the theme toggle) opens the settings page. See [Settings page](#settings-page).
* The sidebar shows whether Jadock is in **dry run** (nothing is stopped) or **auto-stop is active**.
* Small screens: the sidebar becomes a scrolling strip and rows stack like cards.
* The page is one static HTML file with no external resources: the logo is embedded, so it works offline.

### Auto-stop checkbox

Ticking the checkbox tells Jadock to **measure that container and stop it when it has been idle**. Unticked containers are never touched.

* The choice is saved in the database, so it survives restarts of Jadock and recreating the container.
  Containers started by Compose are identified by **project + service** (all replicas of a service share the box);
  other containers by their **name**.
* It takes effect at the next sampling interval. A newly ticked container needs a full idle window before it can be stopped.
* The box is disabled for **Jadock itself** and for containers carrying the label `jadock.protect=true` (never stopped automatically).
  A protected container that was ticked earlier can still be unticked.
* While the request is running the box is disabled. If the server refuses, the page shows the message and puts the box back.
* The sidebar's **Auto-stop** view lists the ticked containers.
* **Upgrading from 0.2:** the label `jadock.autostop` is **no longer read**. Containers that had it are not monitored until you tick their box.
  The other labels (`jadock.protect`, `jadock.idle_minutes`, ...) work as before.

### Container pop-up: measures and deletion

Click a container's **name** (cards and list) to open its pop-up.

**Last measured values** (CPU, memory, I/O):
* Shown **only when Jadock has a measurement** for that container, and only the values it has.
  Otherwise the whole section is hidden.
* Jadock measures **running containers whose Auto-stop box is ticked** that are not protected (and not Jadock itself),
  every sampling interval. Other containers have no measurements; the section does not appear for them.
* CPU is in **percent of one core** (as in `docker stats`), memory is the working set without page cache (with the limit
  Docker reports), I/O is network (rx + tx) and disk (read + write) in bytes per second since the previous sample.
* The pop-up shows how long ago it was measured and updates every 3 s while open. The first sample after a start has
  no I/O rate yet, so network and disk appear one sample later. A stopped container loses its measurements.

**Delete container** (guarded):
* The **Delete** button stays disabled until the text field contains **exactly the container name** (case-sensitive, no extra spaces).
  The server checks this again, so the API cannot be used to skip it.
* Only a container that is **not running** can be deleted: stop it first. Jadock never forces a removal, and it never deletes **its own** container.
* The image and all volumes are kept. If Docker refuses (for example a paused container), its message is shown in the pop-up.
* Every deletion is written to the audit log (`action=delete`, `source=ui`).

### Settings page

The gear opens a page with the **default settings**, grouped as Auto-stop (dry run, sampling interval, grace period),
Container defaults (idle time, stop timeout and CPU ceiling for containers without the matching label), Network and disk I/O,
and Learning. The gear again (or any sidebar item) goes back to the containers. The page has its own address, `/#settings`.

* **Save changes** applies the values **immediately**, with no restart, and stores them in the database (`settings` table).
* The environment variables are the **defaults**. A value saved on this page takes **precedence over the environment** until
  you press **Reset to defaults**. Changed values are marked, and each row shows its default.
* Turning **dry run off** asks for confirmation, because Jadock will then really stop idle containers.
* Container **labels still win** over the container defaults.
* Values are validated in the page and again on the server (ranges are the same as for the environment variables).
  Settings that cannot change at runtime (port, database path, Docker socket, log level) stay environment-only.

### Open links

* Built from the container's **published TCP ports** (`ports:` in Compose), for **every** running container, Jadock itself included. The link uses the host
  name you used to reach Jadock, so `http://127.0.0.1:8080` gives `http://127.0.0.1:8081/`.
* `http` is used, except for container ports 443 and 8443 (`https`).
* Well-known non-web ports (databases, SSH, mail, MQTT, ... e.g. 5432, 6379, 3306, 22) get no automatic link.
* Only **running** containers show links. A container that publishes nothing has none; reach it
  through a reverse proxy or publish a port.
* Override with the label `jadock.url`, for example `jadock.url: "http://{host}:8081/admin"`
  (`{host}` is replaced in the browser), or `jadock.url: "none"` to hide the links. Only `http://`
  and `https://` URLs are accepted; anything else is ignored.
* A port published only on `127.0.0.1` works when your browser is on the same machine as Docker.

## Labels reference

Whether a container is monitored is **not** a label: it is the Auto-stop checkbox on the page. These optional labels fine-tune containers:

| Label | Default | Meaning |
|---|---|---|
| `jadock.protect=true` | off | Never auto-stopped, and its Auto-stop box cannot be ticked. Manual stop still works. |
| `jadock.idle_minutes` | `15` | Minutes of continuous quiet before the container is stopped (0.5 to 10080). |
| `jadock.stop_timeout` | `10` | Seconds of graceful shutdown before SIGKILL (0 to 600). |
| `jadock.url` | automatic | Link shown on a running container: an `http(s)` URL (may contain `{host}`), or `none` to hide links. Default: one link per published web port. |
| `jadock.cpu_ceiling` | `10` | CPU % of **one core** below which a sample counts as quiet. Also the hard upper limit for the learned threshold (0.1 to 100). |

Invalid label values silently fall back to the defaults.

## Environment variables

The settings marked (UI) below can also be changed on the [settings page](#settings-page), which then takes precedence until reset: dry run, learning, sampling interval, grace period, low-I/O options, the learning minimums and percentile, and the three container defaults.

| Variable | Default | Meaning |
|---|---|---|
| `JADOCK_DRY_RUN` | `true` | Only log what would be stopped. |
| `JADOCK_DEFAULT_IDLE_MINUTES` | `15` | Idle minutes for containers without a `jadock.idle_minutes` label (0.5 to 10080). |
| `JADOCK_DEFAULT_STOP_TIMEOUT` | `10` | Graceful stop seconds without a `jadock.stop_timeout` label (0 to 600). |
| `JADOCK_DEFAULT_CPU_CEILING` | `10` | CPU ceiling (% of one core) without a `jadock.cpu_ceiling` label (0.1 to 100). |
| `JADOCK_LEARNING` | `true` | Enable learned thresholds and feedback adjustments. Samples are recorded either way. |
| `JADOCK_SAMPLE_INTERVAL` | `20` | Seconds between samples (5 to 300; 15 to 30 recommended). |
| `JADOCK_MAX_GAP_SECONDS` | auto | A longer gap between two samples discards the interval. Auto = `max(3 x interval, 60)`. |
| `JADOCK_GRACE_MINUTES` | `10` | After a start (UI, or any start event seen) the container is not auto-stopped for this long. |
| `JADOCK_REQUIRE_LOW_IO` | `false` | Also require network and block I/O to be low for a sample to count as quiet. |
| `JADOCK_NET_IDLE_BPS` | `10240` | Network ceiling in bytes/s (rx+tx), used when `REQUIRE_LOW_IO=true`. |
| `JADOCK_BLOCK_IDLE_BPS` | `10240` | Block I/O ceiling in bytes/s (read+write). |
| `JADOCK_LEARN_MIN_HOURS` | `24` | Hours of data before learned thresholds become active. |
| `JADOCK_LEARN_MIN_SAMPLES` | `200` | Gated samples (1-minute aggregates) needed before they become active. |
| `JADOCK_LEARN_PERCENTILE` | `95` | Percentile of quiet samples (90 to 95). |
| `JADOCK_DB_PATH` | `/data/jadock.db` | SQLite file. |
| `JADOCK_DOCKER_HOST` | `unix:///var/run/docker.sock` | Docker endpoint. |
| `JADOCK_SELF_ID` | `$HOSTNAME` | Container id (prefix) or name of Jadock itself. Set it if you override `hostname:`. |
| `JADOCK_HOST` / `JADOCK_PORT` | `0.0.0.0` / `8080` | Listen address inside the container. |
| `JADOCK_LOG_LEVEL` | `INFO` | Python log level. Logs are JSON lines on stdout. |

Invalid values (e.g. `JADOCK_DRY_RUN=ture`) stop Jadock at startup with a clear message.

## API

| Method and path | Notes |
|---|---|
| `GET /api/containers` | `id, name, image, state, running, is_self, autostop, protected`, plus `ui` (`status`, `colour`, `button`, `action`) so the UP/DOWN rule lives only on the server, `links` (list of `{label, url}`; `url` may contain a `{host}` placeholder; empty unless the container is running), and `measures` (`cpu_percent`, `memory_bytes`, `memory_limit_bytes`, `net_bps`, `blk_bps`, `age_s`, each possibly `null`; the whole field is `null` when Jadock has no measurement). |
| `POST /api/containers/{id-or-name}/start` | Needs header `X-Jadock: 1`, otherwise `403`. |
| `POST /api/containers/{id-or-name}/stop` | Same header rule. Immediate (`timeout=0`). `409` for Jadock itself. |
| `GET /api/settings` | `values`, `defaults`, `overridden`, and `fields` (the description the settings page is built from). |
| `POST /api/settings` | Body `{"values": {"dry_run": false}}`. Header `X-Jadock: 1`. All or nothing; `422` with the reason for an invalid value. |
| `POST /api/settings/reset` | Header `X-Jadock: 1`. Back to the environment defaults. |
| `POST /api/containers/{id-or-name}/autostop` | Body `{"enabled": true}`. Header `X-Jadock: 1`. `409` for Jadock itself, or when enabling a protected container. |
| `POST /api/containers/{id-or-name}/delete` | Body `{"confirm_name": "<exact container name>"}`. Header `X-Jadock: 1`. `400` if the text does not match, `409` for Jadock itself or when Docker refuses (e.g. running). |
| `GET /healthz` | `{"status": "ok", "version": "0.3.0"}` |

Errors are always `{"error": "..."}`: `403` header, `404` unknown container, Docker 4xx passed
through (e.g. `409`), `502` for Docker 5xx, `503` if the daemon is unreachable.

## How auto-stop works

Every `JADOCK_SAMPLE_INTERVAL` seconds, for each **running** container whose Auto-stop box is ticked
(not protected, not Jadock), Jadock reads `stats(stream=False)` and computes:

* **CPU %** from the `cpu_stats` / `precpu_stats` deltas: `cpu_delta / system_delta x online_cpus x 100`.
  **Unit: percent of ONE core** (100 = one core fully busy; a 4-core host can show 400).
  Docker's `precpu_stats` is its own previous reading, so each value covers roughly one second.
* **Network rx/tx and block read/write** as bytes/s from the delta between our own two samples.
  A counter that goes backwards (container restarted) discards that interval.

**Idle rule (default):** CPU **< ceiling (10 %)** for `idle_minutes` in a row. With
`JADOCK_REQUIRE_LOW_IO=true`, network and block I/O must also stay under their limits. Then
Jadock stops the container gracefully (`jadock.stop_timeout`) and logs the reason, e.g.
`CPU 2.1% < 10% for 15 min`.

* **Dry run** (default) logs `DRY-RUN: would stop container` and writes a `dry-run` audit row, at most once per idle window.
* **Grace period:** after any start (UI, or a Docker `start` event) the container is left alone for `JADOCK_GRACE_MINUTES`.
* **Timers** use `time.monotonic()`. On Linux that clock **pauses while the machine is suspended**, so a gap
  is detected from whichever of the monotonic or wall clock jumped more. After a gap (laptop sleep/resume,
  stalled host) the interval is discarded and every idle timer restarts from zero.

## Learning function

1. **Gate:** only samples with CPU below the ceiling, and only from quiet runs of at least **5 consecutive minutes** (held back, then released retroactively), are used.
2. **Samples** are aggregated into 1-minute rows (mean CPU / net / block, max CPU) in SQLite, **from day one**, whether or not learning is active.
3. **Key:** compose project + service (`compose:proj/service`), else container name + image.
4. **Threshold** = 95th percentile (configurable 90 to 95) of the last 2000 gated rows + a margin (0.5 points CPU, 1 KiB/s I/O), clamped to **[0.5 %, ceiling]**. It can only move **down** from the ceiling.
5. **Smoothing:** an EWMA with a 24 h half-life, updated at most hourly, so the threshold moves at most half-way to its target per day.
6. **Activation:** only after `JADOCK_LEARN_MIN_HOURS` (24 h) **and** `JADOCK_LEARN_MIN_SAMPLES` (200) gated rows. Before that the fixed defaults apply.
7. **Feedback:** a container started within **5 minutes** of an automatic stop (by you, or any Docker start event) is a false positive. It is logged and stored, the idle window is multiplied by 1.5 (max x4) and the thresholds by 0.7 (min x0.25), always still inside the clamps.

## Persistence

SQLite at `/data/jadock.db` (named volume `jadock-data`): `samples`, `learned`, `audit_log`
(every start/stop/delete with source `ui|controller|dry-run` and reason), `feedback_events`, `settings` (values saved from
the settings page), `autostop` (the ticked containers) and a `schema_version` table (migrations live in `jadock/storage.py`). Upgrades migrate the
database automatically (schema 3 in 0.3.0) and keep the existing data, including the audit log.

```bash
docker compose exec jadock python -c "import sqlite3;[print(r) for r in sqlite3.connect('/data/jadock.db').execute('select datetime(ts,\'unixepoch\'),container_name,action,source,reason from audit_log order by id desc limit 20')]"
```

## Accepted MVP risks

* **No authentication.** Anyone who can reach the port can start, stop and **delete** containers and **change the settings** (including turning dry run off). Deletion is protected only against accidents (the typed-name confirmation), not against a malicious caller.
* **Raw `docker.sock` is mounted** (read-write). Access to it is **root-equivalent on the host**; a bug in Jadock or a malicious request could be used to take over the machine.
* **Plain HTTP.** Traffic is not encrypted.
* **Localhost only by design.** Compose publishes `127.0.0.1:8080:8080`. Changing it to `8080:8080` or a LAN address is an **explicit opt-in and unsafe without authentication**; do not do it on an untrusted network.
* The only protections are: the localhost-only port binding, POST-only state changes that require the custom `X-Jadock: 1` header (basic CSRF protection), a restrictive Content-Security-Policy, and a container running as non-root with a read-only root filesystem and all capabilities dropped.
* **Not covered:** DNS rebinding against the localhost port (a Host-header allow-list is on the roadmap), and any malicious process already running on your machine.

## Assumptions made (where the brief was ambiguous)

* A **gated sample** is a 1-minute aggregate; the "200 samples" minimum therefore means about 200 quiet minutes.
* Feedback adjustments (idle-window and threshold scaling) apply only when `JADOCK_LEARNING=true`; false positives are always recorded.
* A false positive is any start event within 5 minutes after an automatic stop, not only UI clicks. Dry-run never counts.
* The Auto-stop checkbox replaces the `jadock.autostop` label (the label is ignored). Compose containers are keyed by project + service, others by name, so the choice survives recreation.
* `protect` wins over the checkbox; protected containers are not sampled at all.
* Learned I/O thresholds use the same method as CPU, with their own floor (1 KiB/s) and ceiling (the env limits).
* "Default settings" are the environment-configurable values plus the three container-label defaults (idle minutes, stop timeout, CPU ceiling). Saved values override the environment until reset.
* Last measured values come from the auto-stop sampler, so only sampled containers have them; Jadock does not sample every container just to fill the pop-up.
* Deleting never forces and never removes volumes; a running container must be stopped first. The name check is exact.
* Ordering: running first, then stopped, each alphanumeric (natural number order, case-insensitive).
* `GET /api/containers` carries two extra fields beyond the requested list: `ui` and `links`.
* "All the images we can run" is read as **all containers** on the host (every container is a runnable image configuration); images without a container are not listed.
* "Link to connect immediately" is read as a link to the container's published web ports, shown while it is running.
* Jadock identifies itself by its container id via `HOSTNAME`; an overridden `hostname:` is handled via `JADOCK_SELF_ID` or by name.

## Project layout

The build copies the `jadock/` package folder, so it has to be a **subfolder** of the project
(a flat folder with `api.py`, `config.py`, ... next to the `Dockerfile` will not build).

```
jadock/
  assets/            jadock-logo.jpeg (original)  jadock-emblem.png (transparent emblem)
  jadock/            api.py  docker_client.py  controller.py  idle.py  learning.py  links.py  settings_store.py
                     metrics.py  storage.py  config.py  logs.py  main.py  static/index.html
  tests/             pytest suite (CPU %, idle traces incl. sleep/resume, learning, mapping, header check)
  Dockerfile  docker-compose.yml  redeploy.sh  requirements.txt  requirements-dev.txt
```

## Development

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
JADOCK_DB_PATH=./jadock.db python -m jadock     # needs access to a Docker socket
```

## Troubleshooting

* **Build fails with `COPY jadock ./jadock` ... `"/jadock": not found`:** the package folder is
  missing. The project files were probably saved flat (all `.py` files next to the `Dockerfile`),
  e.g. downloaded one by one. Unpack the zip instead, or create `jadock/` (with `__init__.py`)
  and `jadock/static/`, and move the `.py` files into `jadock/` and `index.html` into `jadock/static/`.
  Check with `ls jadock/__init__.py jadock/api.py jadock/static/index.html`.
* **Container restarts at once with `PermissionError` on a `.py` file:** the source files were mode
  600 (private) and the non-root user `jadock` cannot read them. Run `chmod -R u+rwX,go+rX .`
  and rebuild (`docker compose up -d --build`). The Dockerfile also runs `chmod -R a+rX /app`
  after copying, which covers this.
* **Banner "Cannot talk to Docker ... Permission denied":** the container user cannot read the
  socket. Set `DOCKER_GID` to the socket's group (`stat -c '%g' /var/run/docker.sock`) and run
  `docker compose up -d` again. On Docker Desktop use `DOCKER_GID=0`, or uncomment `user: "0:0"`
  in the Compose file.
* **Jadock shows up with an enabled Stop button:** it could not identify itself. Set `JADOCK_SELF_ID` to the container name.
* **Nothing is ever stopped:** you are still in dry-run mode (default). Check `docker logs jadock`.
* **Which version is running?** The page footer, or `curl -s http://127.0.0.1:8080/healthz`. If it is older than the zip you installed, run `bash jadock/redeploy.sh`.
* **Check it is healthy:** `docker compose ps`, `docker logs jadock --tail 20`, `curl -s http://127.0.0.1:8080/healthz`.

## Roadmap (out of scope for the MVP)

Authentication, socket proxy, HTTPS, automatic wake-up proxy for HTTP apps, dependency-aware
start/stop, per-hour baselines, multi-host support, notifications. Also: deleting with volumes or force, measuring every running container on demand, listing images that have no container yet, Host-header allow-list,
decay for false-positive penalties, CPU averaged over the whole sampling interval.
