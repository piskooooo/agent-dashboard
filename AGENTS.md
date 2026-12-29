# agent-dashboard

Read-only "agent office" view: one page showing every Hermes and Codex session
grouped by project, plus a progress bar per project counted from
`docs/TODO.md` checkboxes. The tile grid is the page, Homarr-style: each tile
shows the project name, its logo (or a deterministic emoji fallback), a status
dot (green = running) and a small TODO stat; clicking expands the session list
and the checklist.

This repo's own task list is `docs/TODO.md` — one checkbox per item, kept pruned.

## Hard rules

- **Read-only against Hermes and Codex state.** Never write to `~/.hermes/*.db`
  or `~/.codex/sessions/*`. Hermes DBs are never opened in place (SQLite
  `mode=ro` still creates/rewrites `-shm`): clone db + `-wal` + `-shm` into
  `~/Library/Caches/agent-dashboard/scratch` (APFS clone via `/bin/cp -c`,
  fallback copy), check their (size, mtime_ns) signature before and after,
  retry up to 3x, open the copy, delete it. Changes mid-clone → report the
  source in `status.errors` + stderr, never silently undercount. Codex rollouts
  are only read.
- **Threat model.** Output-dir protection (inode identity, `O_DIRECTORY|O_NOFOLLOW`,
  dirfd writes, template read via dirfd) stops accidents and wrong paths. It
  does not defend against a same-uid attacker racing directory moves mid-run —
  such an attacker can write `~/.hermes` directly.
- `status.json` and `dashboard.html` are generated artifacts — do not hand-edit.
  Change `collect.py` or `template.html` and re-run.
- The progress % is only as truthful as the checkboxes. Count `- [ ]` vs `- [x]`
  lines in `docs/TODO.md` (fallback `TODO.md`); never infer % from commits, message
  counts, or agent claims.
- "running" is an estimate, never ground truth: Hermes = open session with
  activity in the last 15 min; Codex = last event `task_started` (not
  `task_complete`/`turn_aborted`) AND a rollout file touched within 15 min.
  The UI must keep labelling it as estimated.
- Unreadable Hermes DBs are reported (stderr + `status.json` `errors`), never
  silently dropped. Output dirs inside `~/.hermes` or `~/.codex` are refused.

- **What counts as a project.** A card exists for any directory with sessions in
  the window, a TODO list (`docs/TODO.md` or a `*todo*.md` fallback), or a real
  git checkout directly under `~/Documents` (a directory, not a symlink, whose
  `.git` dir/gitfile target has a `HEAD`). Icons come from the repo itself
  (preferred names first, a project-named `*logo*` beats a stock favicon, ≤96 KB,
  third-party marks skipped, symlinks and unreadable files never used) and are
  embedded as data URIs in `status.json`.
- **Deployment is the Unraid NAS.** The Mac runs `scripts/publish.sh` on a Hermes
  cron (every 2 min) to publish `status.json` + `dashboard.html` + `serve.py` into
  `/Volumes/Projects/agent-dashboard-data`; the Unraid container
  `agent-dashboard` (runs `python3 /data/serve.py --data /data --cfg /cfg/overrides.json`,
  template `my-agent-dashboard.xml`; `/data` read-only, `/cfg` read-write) serves that
  share on `http://192.168.1.69:8787/dashboard.html`. `serve.py` adds `GET/POST
  /api/overrides` (pin + group only), writing `/cfg/overrides.json` ←
  `/mnt/user/Projects/agent-dashboard-config`, which the collector reads via
  `AGENT_DASHBOARD_OVERRIDES` and prefers over `projects.json` for pin/group.
  `docker-compose.yml` is the local/dev variant only (static).
- **Group paths and collapsible sections are UI-only state.** A `group` value is a `/`
  separated path ("Parent/Child", segments trimmed); the grid renders nested sections, an
  `Ungrouped` heading when any group exists, and `<button class="ghead">` headers that
  collapse their section. Open/closed state lives in the browser's `localStorage`
  (`agent-dashboard.collapsed`) — never write it into `overrides.json`. Tile pin buttons are
  `.ebtn.tpin` siblings inside `.tw` (never nested inside the tile button); the group editor
  is an explicit Save button + `<datalist>` picker — typing or blur never posts.

## Run

```
python3 collect.py            # one-shot -> status.json + dashboard.html
python3 collect.py --watch    # regenerate every 15s
open dashboard.html
```

## Test

No pytest on the system Python. The test file is self-running:

```
python3 tests/test_collect.py
```

## TODO file convention (per project)

`docs/TODO.md` in any repo under `~/Documents/*`, one task per line:

```
- [ ] still to do
- [x] done
```

Optional sections/headings are ignored by the counter. Keep the list pruned:
finished items stay checked, dropped items get deleted, otherwise the % lies.
