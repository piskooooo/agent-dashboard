# Agent Office

One page showing every Hermes and Codex session on this Mac, grouped by project,
with a progress bar per project from its `docs/TODO.md` checkboxes.

Read-only. It reads:

- `~/.hermes/state.db` + `~/.hermes/profiles/*/state.db` (sessions, queried only on private snapshots under `~/Library/Caches/agent-dashboard/scratch`)
- `~/.codex/sessions/**/rollout-*.jsonl` (rollout metadata + last task event)
- `~/Documents/*/docs/TODO.md` (or `TODO.md`), counting `- [ ]` vs `- [x]`

## Run

```
cd ~/Documents/agent-dashboard
python3 collect.py --watch      # rewrites status.json + dashboard.html every 15s
open dashboard.html             # static snapshot: file:// cannot fetch status.json, so no live refresh
```

For live updates, serve the folder over HTTP and open that URL — the page re-reads
the sibling `status.json` every 15s in place (expanded tile, scroll, filters survive):

```
python3 -m http.server 8787 --bind 127.0.0.1
open http://127.0.0.1:8787/dashboard.html
```

For the Pin + group editor locally, serve through `serve.py` (writes the sidecar
`--cfg` file and exposes `/api/overrides`):

```
mkdir -p out && cp template.html out/
python3 collect.py --out-dir out
python3 serve.py --data out --cfg /tmp/ad-overrides.json --bind 127.0.0.1
open http://127.0.0.1:8787/dashboard.html
```

`python3 collect.py` once takes ~3.5s over a 7-day window. `--days 14` widens it.

## Docker

The container reads the same paths read-only — mounted at their host paths so
session paths recorded in the DBs resolve to the same project dirs — writes
`status.json` + `dashboard.html` into `./out`, and serves them on :8787.

```
docker compose up -d --build
open http://127.0.0.1:8787/dashboard.html
```

The page is published to loopback only by default (it shows private session
titles and paths, with no auth). For LAN access, set `DASHBOARD_BIND=0.0.0.0`
(or a specific interface IP) for that `compose up`. `DASHBOARD_PORT` changes
the published port.

Overrides (compose reads them from the environment or a `.env` file):

- `AGENT_DASHBOARD_HERMES_HOME`, `AGENT_DASHBOARD_CODEX_HOME`,
  `AGENT_DASHBOARD_DOCS_DIR` — data roots; each has a matching read-only volume
  mount at the same path (defaults: `$HOME/.hermes`, `$HOME/.codex`,
  `$HOME/Documents`). `AGENT_DASHBOARD_CACHE_DIR` is the collector's scratch
  dir (container: `/cache`).
- `DAYS` (window, default 7), `INTERVAL` (seconds between collector runs,
  default 15).

The container stops if the collector cannot complete its first run and keeps
serving only while the background watcher is alive.

Known limitation: during shutdown (`docker stop`) the HTTP listener can stay
reachable for up to ~0.1 s while the process exits; it serves the same last
snapshot, nothing is written, and the exit code is 0. The page has no
authentication and is loopback-only by default.

## Unraid (Mac collects, NAS serves)

The session data lives only on the Mac (`~/.hermes/state.db`,
`~/.codex/sessions`), so the collection stays there and the NAS hosts the page:

1. Mac: `scripts/publish.sh` runs `collect.py` in a temp dir and atomically
   copies `status.json` + `dashboard.html` + `serve.py` to
   `/Volumes/Projects/agent-dashboard-data` (`/mnt/user/Projects/agent-dashboard-data`
   on the NAS). A Hermes cron job (`agent-dashboard-publish`, every 2 min, no
   model) runs it: `hermes cron list` shows it.
2. Unraid: container `agent-dashboard` (`python:3.12-slim`) runs
   `python3 /data/serve.py --data /data --cfg /cfg/overrides.json`, with `/data`
   (read-only) as `/mnt/user/Projects/agent-dashboard-data` and `/cfg` (read-write) as
   `/mnt/user/Projects/agent-dashboard-config`.
   Template: `/boot/config/plugins/dockerMan/templates-user/my-agent-dashboard.xml`.

Open `http://<nas>:8787/dashboard.html`. The page still re-reads `status.json`
every 15 s, so it updates within two minutes of the last publish.

## Project icons

Each tile shows the project's own logo when the repo has one: the collector looks
for `apple-touch-icon.*`, `favicon.*`, `icon.*`, `logo.*` or `brand.*`, or any
image whose name contains logo/icon/favicon/brand/mark, preferring those
standard names first and then the shallowest file (skipping `node_modules`,
`dist`, `build`, `output`, `demo`). Third-party marks (realtor, equal-housing,
compliance, social…) and files over 96 KB are ignored; symlinks are never
followed, so an icon must be a real file inside the project.
The icon is embedded in `status.json` as a data URI (no extra file requests).
Projects without a logo get a deterministic emoji instead (keyword-matched from the
project name, else picked by hash from a small pool).

## GitHub link

Expanding a project shows a GitHub link when the repo's `origin` remote points
at GitHub (https or ssh, normalized to `https://github.com/owner/repo`). It is
read with `git config --local --no-includes --get remote.origin.url` alongside the icon;
nothing is fetched from GitHub. The collector needs `git` on PATH (the Docker image
installs it); without git the links are simply omitted.

## Website links

`sites.json` (repo root) maps a project directory name to its live site, e.g.
`"homebase-crm": "https://homebasecrm.com"`. The expanded detail shows that link
next to the GitHub one. Entries must be `https://` URLs; a missing file simply
means no website links.

## Project overrides and history

`projects.json` (repo root, optional) overrides how projects appear:

```json
{ "hide": ["candidate"], "rename": {"homebase-crm": "HomeBase"},
  "emoji": {"agent-dashboard": "🤖"}, "group": {"homebase-crm": "Fat Cat Finance"},
  "pin": ["homebase-crm", "fatcat.finance"] }
```

In the page, pin a project with the 📌 button on its tile (or the Pin/Unpin button in
its expanded panel), and set its group in the expanded panel: type a name (or a nested
path) and press **Save**, or pick an existing group from the field's dropdown. Those call
`/api/overrides` (served by `serve.py`), which writes `overrides.json` in the container's `/cfg`
mount (`/mnt/user/Projects/agent-dashboard-config`); the collector reads it on the next publish
and it takes precedence over `projects.json` for pin and group. When the file is absent the
collector seeds it from `projects.json` pin/group after checking the same limits; if the
legacy values are invalid (or `projects.json` itself is unreadable) no sidecar is created,
`status.json` carries `overrides_state`, and `/api/overrides` refuses edits (409) until a
publish settles the migration — a missing sidecar is only editable when the published state
is a verified `empty`. The controls stay disabled until a valid `/api/overrides` response has
been applied, so the static/local copy stays read-only.

`group` adds a section heading bar in the grid. A group can be a nested path —
`Fat Cat Finance/Real Estate` — which renders as nested sections (`/` separates levels,
each level sorts alphabetically, and a parent's own projects come before its sub-sections);
every sub-section is indented by one tile column. Section headings are filled card-coloured
bars with a chevron. Projects without a group sit under an `Ungrouped` heading whenever any
group exists.
The Pinned, group and Ungrouped headings are buttons that collapse their section; open/closed
state is remembered in the browser's `localStorage` (not in `overrides.json`).
`pin` puts the listed projects first, in that order, under a `Pinned` heading when groups
are in use. The collector also keeps a small
history file in its cache dir (`$AGENT_DASHBOARD_CACHE_DIR/history.json`, default
`~/Library/Caches/agent-dashboard/history.json`) with one row per day (sessions,
todo totals, per-project counts keyed by path) so the expanded detail can draw a
14-day activity sparkline.

The header turns `⚠ stale` when the snapshot is older than 5 minutes; the toolbar filter has
`Has open TODOs`, `Running` and `Needs attention` (open TODOs, no session in 3 days).

## Progress bar

Add `docs/TODO.md` to any repo under `~/Documents`:

```
- [ ] still to do
- [x] done
```

No TODO file → the card says so and shows no %. Projects with a TODO file show
up even when they had no sessions in the window.

## What "running" means

- Hermes: session still open (`end_reason` null) and activity within 15 min.
- Codex: rollout modified within 15 min and last task event `task_started`.
  Both `task_complete` and `turn_aborted` end the task.

It's an inference, not a live heartbeat. Codex Desktop keeps live threads inside
its app-server process, so exited-without-complete runs can show as open.
