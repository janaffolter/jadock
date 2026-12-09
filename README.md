<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logos/napdock-logo-dbg.jpeg">
    <img src="logos/napdock-logo-wbg.jpeg" alt="Napdock: Mini Docker Admin / Idle Optimizer" width="480">
  </picture>
</p>

# Napdock

**Mini Docker Admin / Idle Optimizer.** One small container that gives you a web page to start, stop and
inspect the Docker containers on your machine, and puts the idle ones to sleep for you.

## Purpose

Containers you start "for a moment" tend to keep running: a database for a side project, a self-hosted app you
use twice a week, a test stack from last month. On a laptop or a small home server they quietly eat CPU,
memory and battery.

Napdock solves two small problems:

1. **A simple control panel.** A web page lists every container on the host. You start or stop one with a
   click, open its web interface with one more, and delete it when you are done with it.
2. **Idle containers stop themselves.** Tick the **Auto-stop** checkbox on the containers you want Napdock to
   watch. When one has been quiet (low CPU, optionally low network and disk activity) for long enough, Napdock
   stops it gracefully. Start it again from the page whenever you need it.

Napdock can also **learn** how quiet each container usually is, so its idle threshold fits the container
instead of being one fixed number for everything.

It is made for people running plain **Docker or Docker Compose** on a laptop or home server. It is not for Swarm or Kubernetes.

> **Read the [security notes](#security-notes) first.** Napdock has no login, talks to Docker through the raw
> `docker.sock`, and serves plain HTTP. It is meant to be reachable from your own machine only.

### What you get

* **Container list** with name, image and state. Running containers first, then stopped ones, each in alphanumeric order.
  Switch between **cards** and **list**, filter by name or image, and use the **dark or light** theme.
* **Start / Stop** buttons (a manual stop is immediate) and an **Open** link for every running container that publishes a web port.
* **Auto-stop checkbox** per container (the column right after the status), saved in the database.
* **Container pop-up** (click a name): last measured CPU, memory and I/O, and a guarded **delete** that requires typing the container name.
* **Settings page** (the gear button) for the default values, applied immediately.
* **Dry run by default:** at first Napdock only logs what it *would* stop.
* A **history** of every start, stop and delete in a local SQLite database.

## Docker build

### 1. Copy the GitHub repository

```bash
git clone https://github.com/janaffolter/napdock.git
cd napdock
```

You need Git, Docker Engine and the Docker Compose plugin (v2).

### 2. Build and run

```bash
# Linux: lets the non-root container user reach the Docker socket
export DOCKER_GID=$(stat -c '%g' /var/run/docker.sock)
# Docker Desktop (macOS / Windows): export DOCKER_GID=0

docker compose up -d --build
```

Then open <http://127.0.0.1:8080>.

The page's logo and favicon are `assets/napdock-emblem.png`; the build copies that file into the image, so replace it and rebuild to change the logo.

The Compose file builds the image from the `Dockerfile` (`python:3.12-slim`, non-root user, health check), starts Napdock, and also starts
`napdock-demo-web`, a small nginx container you can use to try the **Auto-stop** checkbox.
Napdock is published on `127.0.0.1` only; see [Security notes](#security-notes) before changing that.

To rebuild after pulling new code, run `git pull` and then `bash redeploy.sh`. It fixes file permissions, detects the socket group,
replaces the running containers and prints the running version. Your data (the `napdock-data` volume) is kept.
Add `--no-cache` to force a full rebuild.

You can also build the image by hand, for several architectures if you wish:

```bash
docker build -t napdock:0.4.1 .
docker buildx build --platform linux/amd64,linux/arm64 -t napdock:0.4.1 .
```

### Or use the ready-made image from GHCR

Napdock is also delivered as a container image on the GitHub Container Registry, so you do not have to build anything:

**`ghcr.io/janaffolter/napdock`**, see the [package page](https://github.com/users/janaffolter/packages/container/package/napdock) for the available tags.

```bash
docker pull ghcr.io/janaffolter/napdock:latest

docker run -d --name napdock --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v napdock-data:/data \
  --group-add "$(stat -c '%g' /var/run/docker.sock)" \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
  --label napdock.protect=true \
  ghcr.io/janaffolter/napdock:latest
```

With Compose, use the published image instead of building it:

```bash
NAPDOCK_IMAGE=ghcr.io/janaffolter/napdock:latest docker compose up -d --no-build --pull always napdock
```

## Using Napdock

### Auto-stop

Tick the **Auto-stop** checkbox of a container. Napdock then measures it every sampling interval (20 s by default) and
stops it, gracefully, when it has been idle for its idle time (15 min by default).

* A container is **idle** when its CPU stays below the ceiling (10 % of one core by default). Optionally, network and disk
  traffic must be low as well.
* The choice is saved, so it survives restarts and recreating the container. Containers created by Compose are
  identified by project and service, other containers by name.
* Nothing is stopped while **dry run** is on (the default). Watch `docker logs -f napdock` for
  `DRY-RUN: would stop container`, then turn dry run off on the settings page.
* A container started by hand gets a **grace period** (10 min by default) in which it is not stopped.
* The checkbox is disabled for Napdock itself and for containers labelled `napdock.protect=true`.

### Labels

Optional labels fine-tune a container. They are read when the container is created, so set them in your Compose file or `docker run`.

| Label | Default | Meaning |
|---|---|---|
| `napdock.protect=true` | off | Never stopped automatically, and its Auto-stop box cannot be ticked. Manual stop still works. |
| `napdock.idle_minutes` | `15` | Minutes of continuous quiet before the container is stopped (0.5 to 10080). |
| `napdock.stop_timeout` | `10` | Seconds of graceful shutdown before the container is killed (0 to 600). |
| `napdock.cpu_ceiling` | `10` | CPU % of **one core** below which a sample counts as quiet (0.1 to 100). |
| `napdock.url` | automatic | Link shown on a running container: an `http(s)` URL (may contain `{host}`), or `none` to hide it. |

```yaml
services:
  myapp:
    image: nginx:alpine
    ports: ["127.0.0.1:8082:80"]
    labels:
      napdock.idle_minutes: "30"
```

### Open links

A running container that publishes TCP ports gets an **Open :PORT** link. It uses the host name you used to reach Napdock, uses `https`
for container ports 443 and 8443, and skips well-known non-web ports (databases, SSH, mail). Override it with the `napdock.url` label.

### Container pop-up

Click a container's name.

* **Last measured values** (CPU in percent of one core, memory, network and disk I/O) appear only when Napdock has a measurement, which means
  the container is running, has Auto-stop ticked and is not protected.
* **Delete container** stays disabled until you type the container's exact name. A container must be stopped first, Napdock never forces a
  removal, never deletes itself, and keeps the image and volumes. The server checks the confirmation again.

### Settings page

The gear button opens the default settings: dry run, sampling interval, grace period, the default idle time, stop timeout and CPU ceiling for
containers without labels, the low-I/O options, and the learning parameters. Changes apply immediately and are saved in the database; they take
precedence over the environment variables until you press **Reset to defaults**. Turning dry run off asks for confirmation.

### Learning

Napdock records how quiet each container is, only counting samples below the CPU ceiling that belong to quiet stretches of at least five minutes.
After 24 hours and 200 samples (both configurable) it sets a per-container idle threshold: the 95th percentile of the quiet samples plus a small
margin, never above the ceiling and never below 0.5 %, and moving slowly towards its target. If you start a container by hand within five minutes of
an automatic stop, Napdock counts it as a mistake and becomes more careful with that container. Samples are recorded from day one, even before learning is active.

## Configuration

Environment variables set the defaults. Those marked (UI) can also be changed on the settings page.

| Variable | Default | Meaning |
|---|---|---|
| `NAPDOCK_DRY_RUN` (UI) | `true` | Only log what would be stopped. |
| `NAPDOCK_SAMPLE_INTERVAL` (UI) | `20` | Seconds between samples (5 to 300; 15 to 30 recommended). |
| `NAPDOCK_GRACE_MINUTES` (UI) | `10` | A container just started is not auto-stopped for this long. |
| `NAPDOCK_DEFAULT_IDLE_MINUTES` (UI) | `15` | Idle minutes for containers without a `napdock.idle_minutes` label. |
| `NAPDOCK_DEFAULT_STOP_TIMEOUT` (UI) | `10` | Graceful stop seconds without a `napdock.stop_timeout` label. |
| `NAPDOCK_DEFAULT_CPU_CEILING` (UI) | `10` | CPU ceiling (% of one core) without a `napdock.cpu_ceiling` label. |
| `NAPDOCK_REQUIRE_LOW_IO` (UI) | `false` | Also require low network and disk traffic for a sample to count as quiet. |
| `NAPDOCK_NET_IDLE_BPS` (UI) | `10240` | Network limit in bytes/s (rx + tx) when low I/O is required. |
| `NAPDOCK_BLOCK_IDLE_BPS` (UI) | `10240` | Disk limit in bytes/s (read + write) when low I/O is required. |
| `NAPDOCK_LEARNING` (UI) | `true` | Learn per-container thresholds. |
| `NAPDOCK_LEARN_MIN_HOURS` (UI) | `24` | Hours of data before learned thresholds become active. |
| `NAPDOCK_LEARN_MIN_SAMPLES` (UI) | `200` | One-minute samples needed before learned thresholds become active. |
| `NAPDOCK_LEARN_PERCENTILE` (UI) | `95` | Percentile of quiet samples (90 to 95). |
| `NAPDOCK_MAX_GAP_SECONDS` | auto | A longer gap between two samples (for example a laptop sleeping) discards the interval and restarts the idle timers. Auto: `max(3 x interval, 60)`. |
| `NAPDOCK_DB_PATH` | `/data/napdock.db` | SQLite database. |
| `NAPDOCK_DOCKER_HOST` | `unix:///var/run/docker.sock` | Docker endpoint. |
| `NAPDOCK_SELF_ID` | `$HOSTNAME` | Container id or name of Napdock itself; set it if you override `hostname:`. |
| `NAPDOCK_HOST` / `NAPDOCK_PORT` | `0.0.0.0` / `8080` | Listen address inside the container. |
| `NAPDOCK_LOG_LEVEL` | `INFO` | Log level. Logs are JSON lines on stdout. |

## API

| Method and path | Notes |
|---|---|
| `GET /api/containers` | All containers with `id, name, image, state, running, is_self, autostop, protected`, plus `ui`, `links` and `measures`. |
| `POST /api/containers/{id-or-name}/start` | Start. |
| `POST /api/containers/{id-or-name}/stop` | Stop immediately. |
| `POST /api/containers/{id-or-name}/autostop` | Body `{"enabled": true}`. |
| `POST /api/containers/{id-or-name}/delete` | Body `{"confirm_name": "<exact container name>"}`. |
| `GET /api/settings`, `POST /api/settings`, `POST /api/settings/reset` | Read, change (`{"values": {...}}`) or reset the defaults. |
| `GET /healthz` | `{"status": "ok", "version": "..."}` |

Every `POST` must carry the header `X-Napdock: 1`, otherwise it is refused with `403` (basic CSRF protection). Errors are always `{"error": "..."}`.

## Security notes

Napdock is deliberately simple. Know what you accept before you run it:

* **No authentication.** Anyone who can reach the port can start, stop and **delete** containers and **change the settings**.
* **The raw `docker.sock` is mounted.** Access to it is root-equivalent on the host.
* **Plain HTTP.** Nothing is encrypted.
* **Local only by default.** Compose publishes `127.0.0.1:8080:8080`. Publishing it on a LAN address is your explicit choice and is **unsafe without authentication**.
* Built-in protections: localhost-only binding, POST-only changes that need the `X-Napdock` header, a strict Content-Security-Policy, a non-root container with a read-only root filesystem and all capabilities dropped, and a typed-name confirmation for deletions (protection against accidents, not against a malicious caller).
* Not covered: DNS rebinding against the localhost port, and malicious software already running on your machine.

## Development

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
NAPDOCK_DB_PATH=./napdock.db python -m napdock     # needs access to a Docker socket
```

The code is a small FastAPI application (`napdock/`) with one static HTML page and no build step: `api.py` (HTTP), `docker_client.py` (Docker SDK),
`controller.py` and `idle.py` (auto-stop), `learning.py`, `metrics.py`, `storage.py` (SQLite, versioned schema), `settings_store.py`, `autostop.py` and `links.py`.

## Releasing (maintainers)

Pushing a version tag publishes the image to GHCR through the GitHub Actions workflow in `.github/workflows/publish-image.yml`:

```bash
# 1. bump __version__ in napdock/__init__.py (and the version in docker-compose.yml / Dockerfile comments), commit and push
# 2. tag the commit with "v" + that version and push the tag
git tag v0.4.2
git push origin v0.4.2
```

The workflow runs the tests, checks that the tag matches `__version__`, builds the image for **linux/amd64 and linux/arm64**, and pushes it to
`ghcr.io/janaffolter/napdock` as `0.4.2`, `0.4`, and `latest` (the short `0` tag appears from version 1.0; pre-release tags such as `v0.5.0-rc1` never get `latest`).
It needs no secret: it logs in to GHCR with the built-in `GITHUB_TOKEN`.

One-time setup, if the package was first pushed by hand with a personal token: open the
[package settings](https://github.com/users/janaffolter/packages/container/napdock/settings), choose **Manage Actions access**, and add this repository with the **Write** role.
Otherwise the push fails with `denied: permission_denied`. Packages first pushed by the workflow are linked to the repository automatically.

## Troubleshooting

* **"Cannot talk to Docker ... Permission denied":** the container user cannot read the socket. Set `DOCKER_GID` to the socket's group
  (`stat -c '%g' /var/run/docker.sock`) and run `docker compose up -d` again. On Docker Desktop use `DOCKER_GID=0`, or uncomment `user: "0:0"` in `docker-compose.yml`.
* **Nothing is ever stopped:** dry run is on (the default). Check `docker logs napdock`, then turn it off on the settings page.
* **Napdock shows an enabled Stop button for itself:** it could not recognise its own container. Set `NAPDOCK_SELF_ID` to the container name.
* **No "Open" link:** the container is not running or publishes no web port. Publish a port or set the `napdock.url` label.
* **Which version is running?** The page footer, or `curl -s http://127.0.0.1:8080/healthz`.

## Roadmap

Authentication, a socket proxy, HTTPS, an automatic wake-up proxy for HTTP apps, dependency-aware start and stop, per-hour baselines,
multi-host support, notifications, deleting with volumes, listing images that have no container yet, a Host-header allow-list.

<!-- Licensing text intentionally not generated here: none exists in the repository, so nothing was added or changed. Add your license section below this line. -->
