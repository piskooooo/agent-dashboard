#!/usr/bin/env python3
"""Agent dashboard collector.

Read-only. Reads Hermes session DBs, Codex rollout files, and per-project
docs/TODO.md checkboxes, then writes status.json + dashboard.html.

Usage:
    python3 collect.py                 # one-shot
    python3 collect.py --watch         # regenerate every 15s
    python3 collect.py --days 14       # widen the window
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import ipaddress
import subprocess
import sys
import tempfile
import unicodedata
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser() if raw else default


HOME = Path.home()
HERMES_HOME = _env_path("AGENT_DASHBOARD_HERMES_HOME", HOME / ".hermes")
CODEX_HOME = _env_path("AGENT_DASHBOARD_CODEX_HOME", HOME / ".codex")
DOCS_DIR = _env_path("AGENT_DASHBOARD_DOCS_DIR", HOME / "Documents")
CACHE_DIR = _env_path("AGENT_DASHBOARD_CACHE_DIR", HOME / "Library/Caches/agent-dashboard")

CHECK_OPEN = re.compile(r"^[ \t]*[-*+][ \t]+\[[ ]\][ \t]+(.+)$", re.M)
CHECK_DONE = re.compile(r"^[ \t]*[-*+][ \t]+\[[xX]\][ \t]+(.+)$", re.M)
CHECK_ITEM = re.compile(r"^[ \t]*[-*+][ \t]+\[([ xX])\][ \t]+(.+)$", re.M)

ACTIVE_WINDOW_S = 900  # "running" = open/task_started with activity within 15 min
LAST_ACTION_MAX = 140  # single-line summary shown for running sessions


# ---------- pure helpers ----------

def format_last_action(text: str, role: str | None = None) -> str:
    """Collapse to one plain line, optional 'role: ' prefix, cap at LAST_ACTION_MAX."""
    s = re.sub(r"\s+", " ", text or "").strip()
    if not s:
        return ""
    if role:
        s = f"{role}: {s}"
    if len(s) > LAST_ACTION_MAX:
        s = s[:LAST_ACTION_MAX - 1].rstrip() + "…"
    return s

def checkbox_items(text: str, limit: int = 500) -> list[dict]:
    """Checkbox lines in file order: [{'done': bool, 'text': str}] (same rule as count_checkboxes)."""
    items = []
    for m in CHECK_ITEM.finditer(text):
        if len(items) >= limit:
            break
        items.append({"done": m.group(1) in "xX", "text": m.group(2).strip()[:400]})
    return items


def count_checkboxes(text: str) -> dict:
    done = len(CHECK_DONE.findall(text))
    openn = len(CHECK_OPEN.findall(text))
    total = done + openn
    pct = round(100.0 * done / total) if total else None
    return {"done": done, "open": openn, "total": total, "pct": pct}


def git_root(path: Path) -> Path | None:
    p = Path(path).expanduser()
    try:
        p = p.resolve()
    except OSError:
        return None
    if p.is_file():
        p = p.parent
    for cand in (p, *p.parents):
        if (cand / ".git").exists():
            return cand
    return None


NO_PROJECT = "(no project)"


def project_for_path(path: str) -> Path | None:
    """Return the canonical project dir for a session cwd, or None for home/unknown."""
    p = Path(path).expanduser() if path else None
    if p is None or str(p) in ("", ".", "/"):
        return None
    root = git_root(p)
    if root:
        return root
    # non-repo working dirs: collapse Codex scratch folders under ~/Documents/Codex
    try:
        # Resolve the base so a relative or symlinked DOCS_DIR still matches.
        docs_codex = (DOCS_DIR / "Codex").resolve()
        rel = p.resolve().relative_to(docs_codex)
        return docs_codex / rel.parts[0] if rel.parts else docs_codex
    except (ValueError, OSError, RuntimeError):
        pass
    try:
        if p.resolve() == HOME.resolve():
            return None
    except OSError:
        pass
    # throwaway worktrees / temp build dirs should not each become a project card
    if str(p).startswith(("/private/var/folders/", "/var/folders/", "/tmp/")):
        return None
    if p.exists() and p.is_dir():
        return p
    return p.parent if str(p) != "/" else None


def _todo_candidates(project_dir: Path):
    seen = set()
    for rel in ("docs/TODO.md", "TODO.md", "docs/todo.md", "todo.md"):
        cand = project_dir / rel
        try:
            info = cand.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            yield cand, exc
            continue
        # Avoid reporting both spellings on case-insensitive volumes.
        key = (info.st_dev, info.st_ino, str(cand.parent))
        if key not in seen:
            seen.add(key)
            yield cand, None
    # Fallback: other checklist names (PROJECT_TODO.md, product-todo.md, backlog-todo.md ...)
    # in docs/ then the repo root, in name order so the pick is deterministic.
    for folder in (project_dir / "docs", project_dir):
        try:
            entries = sorted(folder.iterdir(), key=lambda p: (p.name.lower(), p.name))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            yield folder, exc
            continue
        for cand in entries:
            lower = cand.name.lower()
            if not lower.endswith(".md") or "todo" not in lower:
                continue
            try:
                info = cand.lstat()
            except OSError as exc:
                yield cand, exc
                continue
            key = (info.st_dev, info.st_ino, str(cand.parent))
            if key not in seen:
                seen.add(key)
                yield cand, None


def find_todo(project_dir: Path) -> Path | None:
    selected = load_todo(project_dir)['file']
    return Path(selected) if selected else None


def _object(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value if isinstance(value, str) else None


def _tokens(usage):
    try:
        return int(_object(usage).get('total_tokens', 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _codex_message_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text)
    return " ".join(parts)


def hermes_last_action(con, session_id):
    """Latest non-empty message as 'role: text' from an already-cloned DB."""
    try:
        rows = con.execute(
            "select role, content, timestamp from messages "
            "where session_id = ? and content is not null and trim(content) <> '' "
            "order by coalesce(timestamp, 0) desc, id desc limit 20",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return "", None
    for role, content, ts in rows:
        if not isinstance(content, str):
            continue
        action = format_last_action(content, role if isinstance(role, str) else None)
        if action:
            return action, iso(ts) if isinstance(ts, (int, float)) else None
    return "", None


def parse_codex_rollout(path: Path, cutoff: float | None = None, errors=None) -> dict | None:
    """Read a Codex rollout .jsonl and return a session summary."""
    meta = None
    started = None
    last_at = None
    last_event = None
    tokens = 0
    model = None
    last_action = ""
    last_action_at = None
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise OSError('not a regular file')
        # Keep nonblocking open and descriptor validation for replacements.
        with open(path, "r", encoding="utf-8", errors="replace",
                  opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OSError('not a regular file')
            mtime = info.st_mtime
            if cutoff is not None and mtime < cutoff:
                return None
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(o, dict) or not isinstance(o.get('payload'), dict):
                    continue
                t = o.get("type")
                payload = o['payload']
                ts = _text(o.get('timestamp'))
                if t == "session_meta" and meta is None and payload:
                    meta = payload
                    started = ts
                elif t == "turn_context" and _text(payload.get("model")):
                    model = payload["model"]
                elif t == "token_usage_record":
                    tokens = max(tokens, _tokens(payload.get('usage')))
                elif t == "event_msg":
                    et = payload.get("type")
                    if et in ('task_started', 'task_complete', 'turn_aborted'):
                        last_event = et
                    elif et == "token_count":
                        info = _object(payload.get('info'))
                        tokens = max(tokens, _tokens(info.get('total_token_usage')))
                elif t == "response_item":
                    rt = payload.get("type")
                    action = None
                    if rt == "message" and payload.get("role") == "assistant":
                        action = format_last_action(_codex_message_text(payload.get("content")))
                    elif rt in ("function_call", "custom_tool_call"):
                        tool = _text(payload.get("name"))
                        if tool:
                            ns = _text(payload.get("namespace"))
                            action = format_last_action(f"{ns}.{tool}" if ns else tool, "tool")
                    if action:
                        last_action = action
                        stamp = ts_value(ts, None) if ts else None
                        last_action_at = iso(stamp) if stamp is not None else None
                if ts:
                    last_at = ts
    except OSError as exc:
        _unreadable(path, exc, errors, 'Codex')
        return None
    if not meta:
        return None
    src = meta.get("source") or {}
    sub = src.get("subagent") if isinstance(src, dict) else None
    is_sub = bool(sub)
    parent = _text(meta.get('parent_thread_id')) or _text(meta.get('session_id'))
    nickname = agent_path = None
    if is_sub and isinstance(sub, dict):
        spawn = _object(sub.get('thread_spawn'))
        parent = _text(spawn.get('parent_thread_id')) or parent
        nickname = _text(spawn.get('agent_nickname'))
        agent_path = _text(spawn.get('agent_path'))
    return {
        "id": _text(meta.get('id')) or path.stem,
        "cwd": _text(meta.get('cwd')) or '',
        "originator": _text(meta.get('originator')) or 'codex',
        "subagent": is_sub,
        "parent_id": parent if is_sub else None,
        "nickname": nickname,
        "agent_path": agent_path,
        "model": model,
        "started_at": started,
        "last_at": last_at,
        "last_event": last_event,
        "last_action": last_action,
        "last_action_at": last_action_at,
        "tokens": tokens,
        "file_mtime": mtime,
    }


# ---------- loaders ----------

def _protected(path):
    roots = []
    for root in (HERMES_HOME, CODEX_HOME):
        try:
            roots.append(root.stat())
        except FileNotFoundError:
            continue
    path = path.resolve(strict=True)
    return any(os.path.samestat(parent.stat(), root)
               for parent in (path, *path.parents) for root in roots)


def _signature(files):
    result = {}
    for file in files:
        try:
            info = file.stat()
        except FileNotFoundError:
            continue
        result[file] = (info.st_size, info.st_mtime_ns)
    return result


def _scratch_root():
    cache = _env_path("AGENT_DASHBOARD_CACHE_DIR", HOME / "Library/Caches/agent-dashboard")
    if not cache.is_absolute():
        raise OSError(f"AGENT_DASHBOARD_CACHE_DIR must be an absolute path: {cache}")
    # Resolve first so a ".../x/../cache" spelling cannot create skipped dirs.
    root = cache.resolve() / "scratch"
    for parent in (*reversed(root.parents), root):
        try:
            parent.lstat()
        except FileNotFoundError:
            break
        if _protected(parent):
            raise OSError(f'Protected scratch directory: {parent}')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise OSError(f'Non-private scratch directory: {root}')
    return root


def _stable_copy(files, stack):
    root = _scratch_root()
    for _ in range(3):
        before = _signature(files)
        if files[-1] in before:  # Rollback journal: spilled pages may be uncommitted.
            continue
        with ExitStack() as attempt:
            tmp = Path(tempfile.mkdtemp(dir=root))
            attempt.callback(shutil.rmtree, tmp)
            try:
                for file in before:
                    dst = tmp / file.name
                    try:
                        subprocess.run(['/bin/cp', '-c', file, dst], check=True,
                                       stderr=subprocess.DEVNULL)
                    except (OSError, subprocess.CalledProcessError):
                        shutil.copyfile(file, dst)
            except FileNotFoundError:
                continue
            if files[0] in before and before == _signature(files):
                stack.enter_context(attempt.pop_all())
                return tmp / files[0].name
    raise OSError('unstable SQLite snapshot after 3 attempts')


@contextmanager
def _connect_ro(path: Path):
    path = path.resolve(strict=True)
    files = (path, *(path.with_name(path.name + suffix) for suffix in ('-wal', '-shm', '-journal')))
    with ExitStack() as stack:
        snapshot = _stable_copy(files, stack)
        with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro', uri=True)) as con:
            yield con


class _ErrorList(list):
    """Error accumulator that remembers structured failure identities per run."""

    def __init__(self, *args):
        super().__init__(*args)
        self.seen = set()


def _unreadable(path, exc, errors, source='Hermes'):
    message = f'Unreadable {source} source {path}: {exc}'
    key = (str(path), type(exc).__name__, str(exc))
    if errors is not None:
        # The same failure reached through two sources (e.g. TODO and git lookup)
        # is reported once; a different path or exception is a distinct failure.
        seen = getattr(errors, 'seen', None)
        if seen is not None:
            if key in seen:
                return
            seen.add(key)
        errors.append(message)
    print(message, file=sys.stderr)


def hermes_dbs(hermes_home: Path, errors=None) -> list[Path]:
    dbs = []
    profiles = hermes_home / "profiles"
    homes = [hermes_home]
    try:
        homes.extend(sorted(profiles.iterdir()))
    except FileNotFoundError:
        pass
    except OSError as exc:
        _unreadable(profiles, exc, errors)
    for home in homes:
        db = home / 'state.db'
        try:
            if not stat.S_ISDIR(home.stat().st_mode):
                continue
            db.lstat()  # Distinguish a missing entry from a dangling link.
        except FileNotFoundError:
            continue
        except OSError as exc:
            _unreadable(db, exc, errors)
            continue
        try:
            if not stat.S_ISREG(db.stat().st_mode):
                raise OSError('not a regular file')
            dbs.append(db)
        except OSError as exc:
            _unreadable(db, exc, errors)
    return dbs


def load_hermes(hermes_home: Path, cutoff: float, errors=None, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    out = []
    for db in hermes_dbs(hermes_home, errors):
        profile = "default" if db.parent == hermes_home else db.parent.name
        try:
            with _connect_ro(db) as con:
                rows = con.execute(
                """
                select id, source, coalesce(title, display_name, '') as title,
                       coalesce(git_repo_root, cwd, '') as path,
                       coalesce(last_activity_at, started_at) as la,
                       last_activity_description, end_reason, message_count, model
                from sessions
                where coalesce(last_activity_at, started_at) >= ?
                order by la desc
                """,
                (cutoff,),
                ).fetchall()
                actions = {}
                for sid, source, title, path, la, desc, end_reason, mc, model in rows:
                    if end_reason is None and now - ts_value(la) <= ACTIVE_WINDOW_S:
                        actions[sid] = hermes_last_action(con, sid)
            for sid, source, title, path, la, desc, end_reason, mc, model in rows:
                session = {
                    "harness": "hermes",
                    "profile": profile,
                    "id": sid,
                    "source": source,
                    "title": title,
                    "path": path,
                    "last_at": la,
                    "activity": desc,
                    "open": end_reason is None,
                    "end_reason": end_reason,
                    "message_count": mc,
                    "model": model,
                }
                if sid in actions:
                    session["last_action"], session["last_action_at"] = actions[sid]
                out.append(session)
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            _unreadable(db, exc, errors)
    return out


def load_codex(codex_home: Path, cutoff: float, errors=None) -> list[dict]:
    sessions_dir = codex_home / "sessions"
    try:
        sessions_dir.lstat()
    except FileNotFoundError:
        return []
    except OSError as exc:
        _unreadable(sessions_dir, exc, errors, 'Codex')
        return []

    def report(exc):
        _unreadable(exc.filename or sessions_dir, exc, errors, 'Codex')

    out = []
    for directory, dirs, files in os.walk(sessions_dir, onerror=report):
        for name in dirs[:]:
            child = Path(directory) / name
            try:
                if name.endswith('.jsonl'):
                    dirs.remove(name)
                    _unreadable(child, 'not a regular file', errors, 'Codex')
                elif child.is_symlink():
                    dirs.remove(name)
                    _unreadable(child, 'skipped symlink directory', errors, 'Codex')
            except OSError as exc:
                report(exc)
        for name in files:
            child = Path(directory) / name
            if name.endswith('.jsonl'):
                s = parse_codex_rollout(child, cutoff, errors)
                if s:
                    s["harness"] = "codex"
                    out.append(s)
            else:
                # walk classifies links with inaccessible targets as files.
                try:
                    if child.is_symlink():
                        child.stat()
                except OSError as exc:
                    _unreadable(child, exc, errors, 'Codex')
    return out


def projects_with_todo(docs_dir: Path, errors=None) -> list[Path]:
    """Repos that have a TODO list, whether or not they had agent activity."""
    out = []
    try:
        children = sorted(docs_dir.iterdir())
    except FileNotFoundError:
        return out
    except OSError as exc:
        _unreadable(docs_dir, exc, errors, 'TODO')
        return out
    for child in children:
        try:
            # Hidden directories (relocation leftovers, .git, caches) are not projects.
            if child.name.startswith('.'):
                continue
            if child.is_dir() and next(_todo_candidates(child), None):
                out.append(child)
        except OSError as exc:
            _unreadable(exc.filename or child, exc, errors, 'TODO')
    return out


def _is_git_checkout(child: Path) -> bool:
    """A real checkout directory: not a symlink, and a valid .git dir or gitfile."""
    try:
        st = child.lstat()
    except OSError:
        raise
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    git = child / '.git'
    try:
        gst = git.lstat()
    except OSError:
        return False
    if stat.S_ISDIR(gst.st_mode):
        return _has_head(git)
    if not stat.S_ISREG(gst.st_mode):
        return False
    data = _read_bounded(git, GITFILE_MAX_BYTES)  # read errors propagate
    if len(data) > GITFILE_MAX_BYTES:
        return False  # over-limit gitfile: never parse a prefix
    text = data.decode('utf-8', 'replace')
    if text.endswith('\n'):
        text = text[:-1]
        if text.endswith('\r'):
            text = text[:-1]
    # \Z (not $): an interior newline makes it not a gitfile; other whitespace stays literal
    m = re.match(r'gitdir: (.*)\Z', text)
    if not m:
        return False
    raw = m.group(1)
    if not raw or '\x00' in raw:
        return False
    target = Path(raw)
    if not target.is_absolute():
        target = child / target
    return _has_head(target)


def _read_bounded(path: Path, limit: int) -> bytes:
    """Read at most limit+1 bytes without read-ahead (the fd stops where we read)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        parts = []
        total = 0
        while total <= limit:
            chunk = os.read(fd, min(4096, limit + 1 - total))
            if not chunk:
                break
            parts.append(chunk)
            total += len(chunk)
        return b''.join(parts)
    finally:
        os.close(fd)


def _has_head(gitdir: Path) -> bool:
    """A git directory without HEAD is not a checkout git would accept.

    Missing metadata is absence; permission and I/O failures propagate so the
    collector reports them instead of silently dropping the checkout.
    """
    try:
        if not gitdir.is_dir():
            return False
        info = (gitdir / 'HEAD').stat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode)


def projects_with_git(docs_dir: Path, errors=None) -> list[Path]:
    """Git repos under Documents: they are projects even with no sessions or TODO."""
    out = []
    try:
        children = sorted(docs_dir.iterdir())
    except FileNotFoundError:
        return out
    except OSError as exc:
        _unreadable(docs_dir, exc, errors, 'git')
        return out
    for child in children:
        try:
            if child.name.startswith('.'):
                continue
            if _is_git_checkout(child):
                out.append(child)
        except OSError as exc:
            _unreadable(exc.filename or child, exc, errors, 'git')
    return out


def load_todo(project_dir: Path, errors=None) -> dict:
    empty = {"file": None, "done": 0, "open": 0, "total": 0, "pct": None, "items": []}
    if not project_dir or str(project_dir) in ("", "."):
        return empty
    for todo, lookup_error in _todo_candidates(project_dir):
        try:
            if lookup_error:
                raise lookup_error
            if not stat.S_ISREG(todo.stat().st_mode):
                raise OSError('not a regular file')
            text = todo.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            _unreadable(todo, exc, errors, 'TODO')
            empty['unreadable'] = True
            continue
        counts = count_checkboxes(text)
        items = checkbox_items(text)
        first = CHECK_OPEN.search(text)
        return {**counts, 'file': str(todo), 'items': items,
                'items_truncated': counts['total'] > len(items),
                'first_open': first.group(1).strip()[:400] if first else None}
    return empty


# ---------- project icons ----------

ICON_EXT_MIME = {'.png': 'image/png', '.svg': 'image/svg+xml', '.webp': 'image/webp',
                 '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.ico': 'image/x-icon'}
ICON_MAX_BYTES = 96 * 1024
ICON_PREFERRED = ('apple-touch-icon.png', 'apple-touch-icon.svg', 'favicon.svg',
                  'favicon.png', 'favicon.ico', 'icon.svg', 'icon.png', 'logo.svg',
                  'logo.png', 'logo.webp', 'brand.svg', 'brand.png')
ICON_HINT = ('logo', 'icon', 'favicon', 'apple-touch', 'brand', 'mark')
ICON_SKIP_HINT = ('realtor', 'eho', 'equal-housing', 'compliance', 'social', 'facebook',
                  'instagram', 'twitter', 'google', 'partner', 'badge', 'sponsor', 'screenshot')
ICON_SKIP_DIRS = {'node_modules', '.git', 'dist', 'dist-demo', 'build', 'output', 'out',
                  'coverage', '.next', '.venv', 'venv', '__pycache__', 'demo', 'demos'}
ICON_MAX_DEPTH = 4
GITFILE_MAX_BYTES = 64 * 1024


def _word_tokens(text: str) -> list[str]:
    # Unicode-aware and de-accented: canonically equivalent spellings compare equal and
    # accented or dotted capitals never split into a bare slug token (éfolio, İfolio).
    norm = unicodedata.normalize('NFKD', text.casefold())
    norm = ''.join(ch for ch in norm if not unicodedata.combining(ch))
    return re.findall(r'[^\W_]+', norm)


def _slug_in_stem(stem: str, slug_tokens: list[str]) -> bool:
    """True when the slug appears as whole filename tokens (not a substring)."""
    if not slug_tokens:
        return False
    tokens = _word_tokens(stem)
    n = len(slug_tokens)
    return any(tokens[i:i + n] == slug_tokens for i in range(len(tokens) - n + 1))


def _icon_readable(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        return stat.S_ISREG(info.st_mode) and 0 < info.st_size <= ICON_MAX_BYTES
    except OSError:
        return False
    finally:
        os.close(fd)


def _icon_rank(rel: Path, slug_tokens: list[str] | None = None):
    name = rel.name.lower()
    parts = len(rel.parts)
    stem = name.rsplit('.', 1)[0]
    # A logo named after the project beats a stock template favicon.
    if slug_tokens and 'logo' in _word_tokens(stem) and _slug_in_stem(stem, slug_tokens):
        return (-1, 0, parts, name)
    for i, pref in enumerate(ICON_PREFERRED):
        if name == pref:
            return (0, i, parts, name)
    return (1, 0, parts, len(name), name)


def _icon_candidates(project_dir: Path) -> list[Path]:
    """All eligible icon files in rank order (best first)."""
    if not project_dir:
        return []
    try:
        if not project_dir.is_dir():
            return []
    except OSError:
        return []
    found = []
    slug_tokens = _word_tokens(project_dir.name)
    try:
        for dirpath, dirnames, filenames in os.walk(project_dir):
            dirnames[:] = [d for d in dirnames if d not in ICON_SKIP_DIRS]
            rel_dir = Path(dirpath).relative_to(project_dir)
            if len(rel_dir.parts) >= ICON_MAX_DEPTH:
                dirnames[:] = []
            for fname in filenames:
                lower = fname.lower()
                suffix = Path(lower).suffix
                if suffix not in ICON_EXT_MIME:
                    continue
                stem = lower[:-len(suffix)] if suffix else lower
                if any(bad in stem for bad in ICON_SKIP_HINT) or not any(h in stem for h in ICON_HINT):
                    continue
                fp = Path(dirpath) / fname
                try:
                    rel = fp.relative_to(project_dir)
                    if len(rel.parts) > ICON_MAX_DEPTH:
                        continue
                    # lstat: never follow a symlink, a link could point outside the project
                    info = fp.lstat()
                except OSError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_size == 0
                        or info.st_size > ICON_MAX_BYTES):
                    continue
                key = (_icon_rank(rel, slug_tokens), info.st_size)
                if not _icon_readable(fp):
                    continue
                found.append((key, str(rel), fp))
    except (OSError, ValueError):
        return []
    found.sort(key=lambda item: (item[0], item[1]))
    return [fp for _, _, fp in found]


def find_icon(project_dir: Path) -> Path | None:
    """Best logo/icon file in a project: preferred names at shallowest depth."""
    candidates = _icon_candidates(project_dir)
    return candidates[0] if candidates else None


def _read_icon(icon: Path, project_dir: Path) -> str | None:
    """Data URI for one candidate, or None if it cannot be read safely.

    The icon must be a real (non-symlink) regular file inside the project:
    a symlink could point outside of it, so the open uses O_NOFOLLOW and the
    opened file's identity is checked against the path inside the project.
    """
    try:
        root = project_dir.resolve(strict=True)
        target = icon.resolve(strict=True)
        target.relative_to(root)
        if icon.is_symlink():
            return None
        fd = os.open(icon, os.O_RDONLY | os.O_NOFOLLOW)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0 or info.st_size > ICON_MAX_BYTES:
            return None
        with os.fdopen(fd, 'rb', closefd=False) as fh:
            raw = fh.read(ICON_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    mime = ICON_EXT_MIME.get(icon.suffix.lower())
    if not mime or not raw or len(raw) > ICON_MAX_BYTES:
        return None
    return 'data:' + mime + ';base64,' + base64.b64encode(raw).decode('ascii')


def load_icon(project_dir: Path) -> str | None:
    """Data URI for the project's icon, or None when it has none.

    Tries each ranked candidate in turn: a candidate that fails at read time
    (e.g. an I/O error after the permission check passed) falls back to the
    next one instead of leaving the tile iconless.
    """
    for icon in _icon_candidates(project_dir):
        uri = _read_icon(icon, project_dir)
        if uri:
            return uri
    return None


# ---------- github link ----------

GITHUB_URL_RE = re.compile(
    r'^(?i:ssh://git@github\.com/|git@github\.com:|https?://(?:www\.)?github\.com/)'
    r'([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$')


def github_url(remote: str) -> str | None:
    """Normalize a GitHub remote (https or ssh) to its web URL; other hosts -> None."""
    m = GITHUB_URL_RE.match((remote or '').strip())
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if owner in ('.', '..') or repo in ('.', '..') or repo.endswith('.'):
        return None
    return f'https://github.com/{owner}/{repo}'


CONFIG_MAX_BYTES = 256 * 1024


def _resolve_gitdir(project_dir: Path) -> Path | None:
    git = project_dir / '.git'
    try:
        st = git.lstat()
    except OSError:
        return None
    if stat.S_ISDIR(st.st_mode):
        return git
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        data = _read_bounded(git, GITFILE_MAX_BYTES)
    except OSError:
        return None
    if len(data) > GITFILE_MAX_BYTES:
        return None
    text = data.decode('utf-8', 'replace')
    if text.endswith('\n'):
        text = text[:-1]
        if text.endswith('\r'):
            text = text[:-1]
    m = re.match(r'gitdir: (.*)\Z', text)
    if not m or '\x00' in m.group(1):
        return None
    target = Path(m.group(1))
    if not target.is_absolute():
        target = project_dir / target
    try:
        return target if target.is_dir() else None
    except OSError:
        return None


def _locate_config(project_dir: Path) -> Path | None:
    """Path of the effective git config (common dir for linked worktrees), no git run."""
    gd = _resolve_gitdir(project_dir)
    if gd is None:
        return None
    common = gd
    try:
        text = _read_bounded(gd / 'commondir', 4096).decode('utf-8', 'replace').rstrip('\r\n')
    except OSError:
        text = ''
    if text:
        p = Path(text)
        if not p.is_absolute():
            p = gd / p
        try:
            if p.is_dir():
                common = p
        except OSError:
            pass
    return common / 'config'


def _git_env() -> dict:
    """Environment for git: drop GIT_DIR/GIT_WORK_TREE/etc so the query is bound to -C."""
    return {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}


def _git(project_dir: Path, *args, timeout: int = 5):
    return subprocess.run(['git', '-C', str(project_dir), *args],
                          capture_output=True, env=_git_env(), timeout=timeout)


def load_repo_url(project_dir: Path) -> str | None:
    """https URL of the project's GitHub origin remote, or None.

    Git itself resolves the value; we only make sure the answer belongs to this
    checkout (toplevel == project dir), the config is within the size cap, and
    non-UTF-8 output is tolerated.
    """
    if not project_dir:
        return None
    try:
        if not _is_git_checkout(project_dir):
            return None
    except OSError:
        return None
    # Size-check the effective config BEFORE any git command parses it.
    cfgpath = _locate_config(project_dir)
    if cfgpath is None:
        return None
    try:
        info = cfgpath.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > CONFIG_MAX_BYTES:
            return None
    except OSError:
        return None
    try:
        top = _git(project_dir, 'rev-parse', '--show-toplevel')
    except (OSError, subprocess.SubprocessError):
        return None
    if top.returncode != 0:
        return None
    toplevel = top.stdout.decode('utf-8', 'replace').rstrip('\r\n')
    try:
        if Path(toplevel).resolve() != project_dir.resolve():
            return None
    except OSError:
        return None
    try:
        out = _git(project_dir, 'config', '--local', '--no-includes', '--get',
                   'remote.origin.url')
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return github_url(out.stdout.decode('utf-8', 'replace').rstrip('\r\n'))


# ---------- website links ----------

SITES_MAX_BYTES = 64 * 1024
SITE_HOST_NUM = re.compile(r'[0-9.]+')


def valid_site_url(value) -> bool:
    """Absolute https URL with a real host (rejects 256.256.256.256-style bogus IPs)."""
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(ch.isspace() for ch in value):
        return False
    try:
        sp = urlsplit(value)
    except ValueError:
        return False
    if sp.scheme != 'https' or not sp.hostname:
        return False
    host = sp.hostname
    if SITE_HOST_NUM.fullmatch(host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
    elif '.' not in host:
        return False
    return True


def load_sites(path: Path | None = None) -> dict:
    """Project directory name -> website URL, from sites.json next to collect.py."""
    if path is None:
        path = Path(__file__).with_name('sites.json')
    try:
        if path.stat().st_size > SITES_MAX_BYTES:
            return {}
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and valid_site_url(v)}


# ---------- project overrides + history ----------

PROJECTS_CFG_MAX_BYTES = 64 * 1024
HISTORY_MAX_DAYS = 30
HISTORY_KEEP_DAYS = 14


def read_projects_cfg(path: Path | None = None):
    """Optional projects.json. Returns (cfg, state): 'ok', 'missing' (absent) or 'invalid'."""
    if path is None:
        path = Path(__file__).with_name('projects.json')
    out = {'hide': set(), 'rename': {}, 'emoji': {}, 'group': {}, 'pin': []}
    try:
        os.lstat(path)
    except FileNotFoundError:
        return out, 'missing'
    except OSError:
        return out, 'invalid'
    try:
        st = os.stat(path)
    except OSError:
        return out, 'invalid'
    if not stat.S_ISREG(st.st_mode) or st.st_size > PROJECTS_CFG_MAX_BYTES:
        return out, 'invalid'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return out, 'invalid'
    if not isinstance(data, dict):
        return out, 'invalid'
    hide = data.get('hide')
    if isinstance(hide, list):
        out['hide'] = {h for h in hide if isinstance(h, str)}
    for key in ('rename', 'emoji'):
        m = data.get(key)
        if isinstance(m, dict):
            out[key] = {k: v for k, v in m.items() if isinstance(k, str) and isinstance(v, str) and v}
    # pin/group are certified separately from their lenient read-only display copy: an
    # invalid raw shape or value blocks sidecar writes (state 'invalid') while the baseline
    # display still shows the legacy entries.
    has_pin = 'pin' in data
    has_group = 'group' in data
    raw_pin = data['pin'] if has_pin else []
    raw_group = data['group'] if has_group else {}
    pin = data.get('pin')
    if isinstance(pin, list):
        out['pin'] = [x for x in pin if isinstance(x, str)]
    group = data.get('group')
    if isinstance(group, dict):
        out['group'] = {k: v for k, v in group.items() if isinstance(k, str) and isinstance(v, str) and v}
    if not isinstance(raw_pin, list) or not all(isinstance(x, str) and x for x in raw_pin):
        return out, 'invalid'
    if not isinstance(raw_group, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str) for k, v in raw_group.items()):
        return out, 'invalid'
    validated = validate_overrides({'pin': raw_pin, 'group': raw_group})
    if validated is None:
        return out, 'invalid'
    out['pin'] = validated['pin']
    out['group'] = validated['group']
    return out, 'ok'


def load_projects_cfg(path: Path | None = None) -> dict:
    """Optional projects.json: {"hide": [...], "rename": {name: label}, "emoji": {name: emoji}}."""
    cfg, _ = read_projects_cfg(path)
    return cfg


OVERRIDES_MAX_ITEMS = 500
OVERRIDES_MAX_LEN = 200


def _utf8_ok(*vals) -> bool:
    for v in vals:
        try:
            v.encode('utf-8')
        except UnicodeEncodeError:
            return False
    return True


def validate_overrides(data):
    """Check pin/group against the serve.py API contract; None when unacceptable."""
    if not isinstance(data, dict) or set(data) - {'pin', 'group'}:
        return None
    pin = data.get('pin', [])
    group = data.get('group', {})
    if not isinstance(pin, list) or len(pin) > OVERRIDES_MAX_ITEMS:
        return None
    if not all(isinstance(x, str) and 0 < len(x) <= OVERRIDES_MAX_LEN and _utf8_ok(x) for x in pin):
        return None
    if not isinstance(group, dict) or len(group) > OVERRIDES_MAX_ITEMS:
        return None
    for k, v in group.items():
        if not (isinstance(k, str) and 0 < len(k) <= OVERRIDES_MAX_LEN and _utf8_ok(k)
                and isinstance(v, str) and len(v) <= OVERRIDES_MAX_LEN and _utf8_ok(v)):
            return None
    out = {'pin': list(pin), 'group': {k: v for k, v in group.items() if v}}
    try:
        encoded = json.dumps(out, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        return None
    return out if len(encoded) <= PROJECTS_CFG_MAX_BYTES else None


def read_overrides(path: Path | None = None):
    """Return (cfg, state): state is 'ok', 'missing' or 'invalid' (exists but not usable)."""
    if path is None:
        env = os.environ.get('AGENT_DASHBOARD_OVERRIDES')
        if not env:
            return None, 'missing'
        path = Path(env)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, 'missing'
    except OSError:
        return None, 'invalid'
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > PROJECTS_CFG_MAX_BYTES:
        return None, 'invalid'
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        return None, 'invalid'
    try:
        with os.fdopen(fd, 'rb') as fh:
            raw = fh.read(PROJECTS_CFG_MAX_BYTES + 1)
    except (OSError, ValueError):
        return None, 'invalid'
    if len(raw) > PROJECTS_CFG_MAX_BYTES:
        return None, 'invalid'
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, 'invalid'
    cfg = validate_overrides(data)
    if cfg is None:
        return None, 'invalid'
    return cfg, 'ok'


def load_overrides(path: Path | None = None):
    """Page-edited pin/group overrides (AGENT_DASHBOARD_OVERRIDES). None when absent/invalid."""
    cfg, _ = read_overrides(path)
    return cfg


def overrides_path_refused(path: Path) -> bool:
    """Refuse the overrides sidecar inside Hermes/Codex/Documents state or as a symlink/dir."""
    try:
        if path.is_symlink() or path.is_dir():
            return True
    except OSError:
        return True
    abspath = Path(os.path.abspath(str(path)))
    for root in (HERMES_HOME, CODEX_HOME, DOCS_DIR):
        if _path_within(path, root) or _path_within(abspath, root):
            return True
        a = unicodedata.normalize('NFC', str(abspath)).rstrip('/')
        b = unicodedata.normalize('NFC', os.path.abspath(str(root))).rstrip('/')
        if b and (a == b or a.startswith(b + '/')):
            return True
    return False


def seed_overrides(path: Path, legacy: dict) -> bool:
    """Atomically create overrides.json from legacy pin/group only when absent and valid."""
    cfg = validate_overrides(legacy)
    if cfg is None or overrides_path_refused(path):
        return False
    try:
        payload = json.dumps(cfg, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        return False
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(payload)
        except OSError:
            return False
        try:
            os.link(tmp, path)   # atomic no-replace create
            return True
        except OSError:
            # FileExistsError (another writer won) or no hard-link support: never expose a
            # partially written final path — refuse creation instead.
            return False
    except OSError:
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def migrate_overrides(legacy: dict, path: Path | None = None, legacy_state: str = 'ok'):
    """Pick effective pin/group and report migration state.

    Returns (pin, group, state); state is 'ok' (valid sidecar), 'seeded' (sidecar created
    from legacy this run), 'seed_failed' (legacy exists but failed validation, so no
    sidecar was created), 'invalid' (an existing sidecar is unreadable), 'legacy_invalid'
    (projects.json itself is unreadable/malformed, so legacy state is unknown),
    'legacy_unmigrated' (nonempty legacy pin/group with no sidecar path configured) or
    'empty' (no sidecar and the verified projects.json has nothing to migrate).
    """
    over, state = read_overrides(path)
    legacy_pin = list(legacy.get('pin', []))
    legacy_group = dict(legacy.get('group', {}))
    if state == 'ok':
        return over['pin'], over['group'], 'ok'
    if state == 'invalid':
        return legacy_pin, legacy_group, 'invalid'
    if legacy_state == 'invalid':
        return legacy_pin, legacy_group, 'legacy_invalid'
    env = str(path) if path is not None else (os.environ.get('AGENT_DASHBOARD_OVERRIDES') or '')
    if legacy_pin or legacy_group:
        if not env:
            return legacy_pin, legacy_group, 'legacy_unmigrated'
        if seed_overrides(Path(env), {'pin': legacy_pin, 'group': legacy_group}):
            return legacy_pin, legacy_group, 'seeded'
        return legacy_pin, legacy_group, 'seed_failed'
    return legacy_pin, legacy_group, 'empty'


def history_path() -> Path:
    return CACHE_DIR / 'history.json'


def load_history(path: Path | None = None) -> dict:
    path = path or history_path()
    try:
        if path.stat().st_size > 512 * 1024:
            return {}
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) and isinstance(data.get('days'), dict) else {}


def _history_locked(path: Path):
    """Context manager: yields True after an exclusive flock, False if it cannot be taken."""
    import contextlib

    @contextlib.contextmanager
    def cm():
        lock = path.with_name(path.name + '.lock')
        fd = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            yield False
            return
        try:
            yield True
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    return cm()


_HISTORY_AVOID: list = []


def _path_within(path: Path, root: Path) -> bool:
    """Ancestry by file identity when both exist (handles case/normalisation aliases on
    APFS and keeps distinct names distinct on case-sensitive volumes); otherwise an exact
    NFC string compare on the realpaths."""
    try:
        a = os.path.realpath(str(path))
        b = os.path.realpath(str(root))
    except OSError:
        return False
    cur = Path(a)
    rootp = Path(b)
    while True:
        try:
            if cur.exists() and rootp.exists() and os.path.samefile(cur, rootp):
                return True
        except OSError:
            pass
        if cur == cur.parent:
            break
        cur = cur.parent
    na = unicodedata.normalize('NFC', a).rstrip('/')
    nb = unicodedata.normalize('NFC', b).rstrip('/')
    return bool(nb) and (na == nb or na.startswith(nb + '/'))


def record_history(status: dict, path: Path | None = None, hide=None) -> list:
    """Append today's per-project summary to the history file (bounded, private, atomic)."""
    path = path or history_path()
    hide = set(hide or ())
    served = [Path(x) for x in os.environ.get('AGENT_DASHBOARD_SERVED_DIRS', '').split(os.pathsep) if x]
    one = os.environ.get('AGENT_DASHBOARD_SERVED_DIR')
    if one:
        served.append(Path(one))
    # never write history into a source tree or a served output directory. Check the actual
    # slot (symlinks are refused) and its lock/temp neighbours, not just the resolved target.
    for slot in (path, path.with_name(path.name + '.lock')):
        try:
            if slot.is_symlink():
                return []
        except OSError:
            return []
    for b in list((HERMES_HOME, CODEX_HOME, DOCS_DIR)) + list(_HISTORY_AVOID) + served:
        if _path_within(path, b) or _path_within(b, path):
            return []
    with _history_locked(path) as got:
        if not got:
            return []  # couldn't lock: skip rather than race an unlocked write
        return _record_history_locked(status, path, hide)


def _record_history_locked(status: dict, path: Path, hide: set) -> list:
    hist = load_history(path)
    days = hist.setdefault('days', {})
    day = (status.get('generated_at') or '')[:10] or time.strftime('%Y-%m-%d', time.gmtime())
    days[day] = {
        'sessions': status['totals'].get('hermes_sessions', 0) + status['totals'].get('codex_sessions', 0),
        'todo_done': status['totals'].get('todo_done', 0),
        'todo_total': status['totals'].get('todo_total', 0),
        'projects': {str(p.get('path') or p['name']): {
            'sessions': (p.get('hermes_total') or 0) + (p.get('codex_total') or 0),
            'done': (p.get('todo') or {}).get('done', 0),
            'total': (p.get('todo') or {}).get('total', 0),
            'pct': (p.get('todo') or {}).get('pct')} for p in status['projects']},
    }
    # hidden projects never leak through history rows (drop them from every retained day)
    bad = set()
    for k, d in days.items():
        proj = d.get('projects')
        if not isinstance(proj, dict):
            continue
        for key in list(proj):
            base = Path(key).name if ('/' in key) else key
            if base in hide:
                v = proj.pop(key)
                if isinstance(v, dict):
                    n = v.get('sessions', 0)
                    if isinstance(n, (int, float)):
                        d['sessions'] = max(0, int(d.get('sessions', 0)) - int(n))
                    dd, dt = v.get('done'), v.get('total')
                    if isinstance(dd, (int, float)) and isinstance(dt, (int, float)):
                        if 'todo_done' in d: d['todo_done'] = max(0, int(d.get('todo_done', 0)) - int(dd))
                        if 'todo_total' in d: d['todo_total'] = max(0, int(d.get('todo_total', 0)) - int(dt))
                    elif 'todo_done' in d or 'todo_total' in d:
                        # legacy row without per-project todo counts: aggregates can't be corrected
                        bad.add(k)
    for k in bad:
        days.pop(k, None)
    # calendar bound
    try:
        today = datetime.strptime(day[:10], '%Y-%m-%d').date()
    except ValueError:
        today = datetime.now(timezone.utc).date()
    for k in list(days):
        try:
            if (today - datetime.strptime(k[:10], '%Y-%m-%d').date()).days > HISTORY_MAX_DAYS:
                days.pop(k, None)
        except ValueError:
            days.pop(k, None)
    # byte bound: drop oldest rows until the file fits (even a single oversized row is dropped)
    encoded = json.dumps(hist, separators=(',', ':')).encode('utf-8')
    while len(encoded) > 200 * 1024 and days:
        days.pop(min(days))
        encoded = json.dumps(hist, separators=(',', ':')).encode('utf-8') if days else b'{"days":{}}'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(encoded)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass
    recent = sorted(days)[-HISTORY_KEEP_DAYS:]
    return [{'date': d, 'sessions': days[d].get('sessions', 0),
             'todo_done': days[d].get('todo_done', 0), 'todo_total': days[d].get('todo_total', 0),
             'projects': days[d].get('projects', {})} for d in recent]


# ---------- assembly ----------

def iso(ts) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    return str(ts)


def ts_value(ts, fallback=0.0):
    try:
        epoch = (float(ts) if isinstance(ts, (int, float)) else
                 datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp())
        datetime.fromtimestamp(epoch, tz=timezone.utc)
        return epoch
    except (ValueError, OverflowError, OSError):
        return fallback


def build_status(days: int = 7, now: float | None = None) -> dict:
    now = now or time.time()
    cutoff = now - days * 86400
    errors = _ErrorList()
    hermes = load_hermes(HERMES_HOME, cutoff, errors, now=now)
    codex = load_codex(CODEX_HOME, cutoff, errors)

    projects: dict[str, dict] = {}

    def bucket(path_str: str) -> dict:
        p = project_for_path(path_str or "")
        if p is None:
            key = NO_PROJECT
            name, path = NO_PROJECT, ""
        else:
            key = str(p)
            name, path = p.name if p.name else str(p), str(p)
        if key not in projects:
            projects[key] = {
                "name": name,
                "path": path,
                "todo": {"file": None, "done": 0, "open": 0, "total": 0, "pct": None, "items": []},
                "icon": None,
                "repo": None,
                "site": None,
                "hermes": [],
                "codex": [],
                "last_at": 0.0,
            }
        return projects[key]

    for s in hermes:
        la = ts_value(s["last_at"])
        s["state"] = "running" if (s["open"] and now - la <= ACTIVE_WINDOW_S) else ("open" if s["open"] else "closed")
        if s["state"] == "running":
            s.setdefault("last_action", "")
            s.setdefault("last_action_at", None)
        else:
            s.pop("last_action", None)
            s.pop("last_action_at", None)
        s["last_at"] = iso(s["last_at"])
        try:
            b = bucket(s["path"])
        except (ValueError, RuntimeError, OSError):
            b = bucket('')
        b["hermes"].append(s)
        b["last_at"] = max(b["last_at"], la)

    for s in codex:
        for field in ('started_at', 'last_at'):
            if ts_value(s[field], None) is None:
                s[field] = iso(s['file_mtime'])
        la = ts_value(s['last_at'])
        running = s["last_event"] == "task_started" and 0 <= now - s["file_mtime"] <= ACTIVE_WINDOW_S
        s["state"] = "running" if running else ("open" if s["last_event"] == "task_started" else "done")
        if s["state"] == "running":
            s.setdefault("last_action", "")
            s.setdefault("last_action_at", None)
        else:
            s.pop("last_action", None)
            s.pop("last_action_at", None)
        s["last_at"] = iso(s["last_at"])
        s.pop("file_mtime", None)
        try:
            b = bucket(s["cwd"])
        except (ValueError, RuntimeError, OSError):
            b = bucket('')
        b["codex"].append(s)
        b["last_at"] = max(b["last_at"], la)

    for todo_dir in projects_with_todo(DOCS_DIR, errors):
        try:
            bucket(str(todo_dir))
        except (ValueError, RuntimeError, OSError) as exc:
            _unreadable(todo_dir, exc, errors, 'TODO')

    for repo_dir in projects_with_git(DOCS_DIR, errors):
        try:
            bucket(str(repo_dir))
        except (ValueError, RuntimeError, OSError) as exc:
            _unreadable(repo_dir, exc, errors, 'git')

    sites = load_sites()
    for b in projects.values():
        b["todo"] = load_todo(Path(b["path"]), errors) if b["path"] else {
            "file": None, "done": 0, "open": 0, "total": 0, "pct": None, "items": []}
        b["icon"] = load_icon(Path(b["path"])) if b["path"] else None
        b["repo"] = load_repo_url(Path(b["path"])) if b["path"] else None
        b["site"] = sites.get(b["name"])
        b["hermes"].sort(key=lambda s: -ts_value(s["last_at"]))
        b["codex"].sort(key=lambda s: -ts_value(s["last_at"]))
        b["last_at"] = iso(b["last_at"]) if b["last_at"] else None
        b["running"] = sum(1 for s in b["hermes"] + b["codex"] if s["state"] == "running")
        # keep the card list readable: newest 12 per harness, count the rest
        b["hermes_total"] = len(b["hermes"])
        b["codex_total"] = len(b["codex"])
        b["hermes"] = b["hermes"][:12]
        b["codex"] = b["codex"][:12]

    cfg, projects_cfg_state = read_projects_cfg()
    pin, group, overrides_state = migrate_overrides(
        {'pin': cfg['pin'], 'group': cfg['group']}, legacy_state=projects_cfg_state)
    cfg['pin'] = pin
    cfg['group'] = group
    if cfg['hide']:
        for k in [k for k, b in projects.items() if b['name'] in cfg['hide']]:
            projects.pop(k, None)
    plist = sorted(projects.values(), key=lambda b: -ts_value(b["last_at"]))
    for b in plist:
        if b['name'] in cfg['rename']:
            b['label'] = cfg['rename'][b['name']]
        if b['name'] in cfg['emoji']:
            b['emoji'] = cfg['emoji'][b['name']]
        if b['name'] in cfg['group']:
            b['group'] = cfg['group'][b['name']]
        if b['name'] in cfg['pin']:
            b['pin'] = cfg['pin'].index(b['name'])
    totals = {
        "projects": len(plist),
        "hermes_sessions": sum(b.get("hermes_total", 0) for b in plist),
        "codex_sessions": sum(b.get("codex_total", 0) for b in plist),
        "running": sum(b["running"] for b in plist),
        "todo_done": sum(b["todo"]["done"] for b in plist),
        "todo_total": sum(b["todo"]["total"] for b in plist),
    }
    status = {
        "generated_at": iso(now),
        "errors": errors,
        "window_days": days,
        "totals": totals,
        "projects": plist,
        "overrides": {"pin": cfg['pin'], "group": cfg['group']},
        "overrides_state": overrides_state,
    }
    try:
        status["history"] = record_history(status, hide=cfg["hide"])
    except Exception:
        status["history"] = []
    return status


def render_html(status: dict, tpl: str) -> str:
    payload = json.dumps(status).replace('<', r'\u003c')
    return tpl.replace("__STATUS_JSON__", payload)


def _fd_path(fd):
    if hasattr(fcntl, 'F_GETPATH'):
        raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
        return Path(os.fsdecode(raw.split(b'\0', 1)[0]))
    return Path(os.readlink(f'/proc/self/fd/{fd}'))


def _publish(fd, name, text):
    tmp = f'.{name}.{secrets.token_hex(12)}'
    file = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(file, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError:
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--watch", action="store_true", help="regenerate every --interval seconds")
    ap.add_argument("--interval", type=int, default=15)
    ap.add_argument("--out-dir", default=str(Path(__file__).resolve().parent))
    args = ap.parse_args(argv)

    try:
        out_dir = Path(args.out_dir).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        ap.error(f'Refusing output directory {args.out_dir}: {exc}')

    def once() -> dict:
        try:
            expected = out_dir.stat()
            if not stat.S_ISDIR(expected.st_mode):
                ap.error(f'Refusing non-directory output path: {out_dir}')
            if _protected(out_dir):
                ap.error(f'Refusing protected output directory: {out_dir}')
            fd = os.open(out_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            ap.error(f'Refusing output directory {out_dir}: {exc}')
        try:
            def verify():
                actual = _fd_path(fd)
                if (not os.path.samestat(expected, os.fstat(fd)) or _protected(actual)
                        or not os.path.samestat(expected, actual.stat())
                        or not os.path.samestat(expected, out_dir.stat())):
                    ap.error(f'Refusing redirected output directory: {out_dir}')

            verify()
            outputs = ('status.json', 'dashboard.html')
            for name in outputs:
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(info.st_mode) or info.st_nlink > 1:
                    ap.error(f'Refusing linked output: {out_dir / name}')
            _HISTORY_AVOID[:] = [out_dir]
            status = build_status(days=args.days)
            verify()
            try:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                template_fd = os.open('template.html', flags, dir_fd=fd)
                try:
                    if not stat.S_ISREG(os.fstat(template_fd).st_mode):
                        ap.error('Refusing template.html: not a regular file')
                    with os.fdopen(template_fd, encoding='utf-8', closefd=False) as template:
                        tpl = template.read()
                finally:
                    os.close(template_fd)
            except (OSError, UnicodeError) as exc:
                ap.error(f'Refusing to read template.html: {exc}')
            contents = (json.dumps(status, indent=2), render_html(status, tpl))
            for name, text in zip(outputs, contents):
                verify()
                _publish(fd, name, text)
            return status
        finally:
            os.close(fd)

    status = once()
    t = status["totals"]
    print(
        f"{status['generated_at']}  projects={t['projects']} hermes={t['hermes_sessions']} "
        f"codex={t['codex_sessions']} running={t['running']} todo={t['todo_done']}/{t['todo_total']}"
    )
    if args.watch:
        try:
            while True:
                time.sleep(args.interval)
                status = once()
                t = status["totals"]
                print(
                    f"{status['generated_at']}  projects={t['projects']} hermes={t['hermes_sessions']} "
                    f"codex={t['codex_sessions']} running={t['running']} todo={t['todo_done']}/{t['todo_total']}",
                    flush=True,
                )
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
