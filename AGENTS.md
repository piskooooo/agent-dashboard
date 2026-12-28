# agent-dashboard

Read-only "agent office" view: one page showing every Hermes and Codex session
grouped by project, plus a progress bar per project counted from
`docs/TODO.md` checkboxes.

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
