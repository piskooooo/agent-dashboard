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

`python3 collect.py` once takes ~3.5s over a 7-day window. `--days 14` widens it.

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
