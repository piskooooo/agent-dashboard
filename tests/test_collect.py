# Node.js is required only for the template execution test.
import shutil
import json
import io
import os
import sqlite3
import subprocess
import unittest
from contextlib import closing, redirect_stderr
from unittest.mock import patch
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import collect  # noqa: E402


def test_count_checkboxes_counts_open_done_and_nested():
    text = """
# TODO
- [ ] one
- [x] two
  - [X] nested done
* [ ] star open
- [ ] 
not a checkbox [ ] here
"""
    c = collect.count_checkboxes(text)
    assert c == {"done": 2, "open": 2, "total": 4, "pct": 50}


def test_count_checkboxes_empty():
    c = collect.count_checkboxes("no boxes")
    assert c["total"] == 0 and c["pct"] is None


def test_checkbox_items_matches_counts_and_order():
    text = "# TODO\n- [ ] first\n- [x] second\n  - [X] nested third\n- not a box\n"
    items = collect.checkbox_items(text)
    assert [i["done"] for i in items] == [False, True, True]
    assert [i["text"] for i in items] == ["first", "second", "nested third"]
    c = collect.count_checkboxes(text)
    assert len(items) == c["total"] and sum(i["done"] for i in items) == c["done"]


def test_checkbox_items_respects_limit():
    text = "\n".join(f"- [ ] item {n}" for n in range(10))
    assert len(collect.checkbox_items(text, limit=4)) == 4


def test_load_todo_falls_back_to_other_checklist_names():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "docs").mkdir()
        (root / "docs" / "product-todo.md").write_text("- [ ] a\n- [x] b\n")
        t = collect.load_todo(root)
        assert t["file"].endswith("docs/product-todo.md")
        assert (t["total"], t["done"], t["open"]) == (2, 1, 1)


def test_load_todo_prefers_fixed_name_over_fallback():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "docs").mkdir()
        (root / "docs" / "TODO.md").write_text("- [ ] canonical\n")
        (root / "docs" / "PROJECT_TODO.md").write_text("- [ ] other\n- [ ] other2\n")
        t = collect.load_todo(root)
        assert t["file"].endswith("docs/TODO.md") and t["total"] == 1


def test_load_todo_fallback_in_repo_root():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "PROJECT_TODO.md").write_text("- [ ] root item\n")
        assert collect.load_todo(root)["total"] == 1


def test_git_root_walks_up():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "repo"
        (root / ".git").mkdir(parents=True)
        deep = root / "a" / "b"
        deep.mkdir(parents=True)
        assert collect.git_root(deep) == root.resolve()


def test_git_root_none_outside_repo():
    with tempfile.TemporaryDirectory() as d:
        assert collect.git_root(Path(d)) is None


def test_project_for_path_collapses_codex_scratch():
    scratch = Path.home() / "Documents" / "Codex" / "2026-12-26" / "some-slug"
    p = collect.project_for_path(str(scratch))
    assert p == Path.home() / "Documents" / "Codex" / "2026-12-26"


def test_project_for_path_home_and_empty_are_no_project():
    assert collect.project_for_path(str(Path.home())) is None
    assert collect.project_for_path("") is None
    assert collect.project_for_path("/private/var/folders/xx/T/worktree") is None


def test_project_for_path_codex_scratch_with_symlinked_docs_dir():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        real = root / 'real' / 'Codex' / '2026-12-26'
        real.mkdir(parents=True)
        link = root / 'Documents'
        link.symlink_to(root / 'real')
        with patch.object(collect, 'DOCS_DIR', link):
            assert collect.project_for_path(str(real / 'slug')) == real.resolve()


def test_project_for_path_codex_scratch_with_relative_docs_dir():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        real = root / 'Documents' / 'Codex' / '2026-12-26'
        real.mkdir(parents=True)
        cwd = os.getcwd()
        os.chdir(root)
        try:
            with patch.object(collect, 'DOCS_DIR', Path('Documents')):
                assert collect.project_for_path(str(real / 'slug')) == real.resolve()
        finally:
            os.chdir(cwd)


def test_project_for_path_ignores_looping_codex_symlink():
    with tempfile.TemporaryDirectory(dir=os.path.expanduser('~/Library/Caches')) as d:
        root = Path(d)
        docs = root / 'Documents'
        proj = docs / 'myrepo'
        proj.mkdir(parents=True)
        (docs / 'Codex').symlink_to(docs / 'Codex')  # self-referential loop
        with patch.object(collect, 'DOCS_DIR', docs):
            assert collect.project_for_path(str(proj)) == proj


def test_scratch_root_rejects_relative_cache_dir():
    with patch.dict(os.environ, {'AGENT_DASHBOARD_CACHE_DIR': 'rel/cache'}), \
            patch.multiple(collect, HERMES_HOME=Path('/nonexistent-h'), CODEX_HOME=Path('/nonexistent-c')):
        try:
            collect._scratch_root()
        except OSError as exc:
            assert 'absolute' in str(exc)
        else:
            raise AssertionError('expected OSError')


def test_parse_codex_rollout_basic():
    lines = [
        {"timestamp": "2026-12-28T04:04:42Z", "type": "session_meta",
         "payload": {"id": "abc", "cwd": "/x/proj", "originator": "Codex Desktop"}},
        {"timestamp": "2026-12-28T04:04:43Z", "type": "turn_context", "payload": {"model": "gpt-6.3-astra"}},
        {"timestamp": "2026-12-28T04:04:43Z", "type": "event_msg", "payload": {"type": "task_started"}},
        {"timestamp": "2026-12-28T04:05:00Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 1234}}}},
        {"timestamp": "2026-12-28T04:06:00Z", "type": "event_msg", "payload": {"type": "task_complete"}},
    ]
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "rollout-x.jsonl"
        f.write_text("\n".join(json.dumps(x) for x in lines))
        s = collect.parse_codex_rollout(f)
    assert s["id"] == "abc" and s["cwd"] == "/x/proj"
    assert s["last_event"] == "task_complete"
    assert s["tokens"] == 1234 and s["model"] == "gpt-6.3-astra"
    assert s["subagent"] is False


def test_parse_codex_rollout_subagent():
    lines = [
        {"timestamp": "2026-12-28T04:04:42Z", "type": "session_meta",
         "payload": {"id": "sub1", "cwd": "/x/proj", "originator": "Codex Desktop",
                     "source": {"subagent": {"thread_spawn": {
                         "parent_thread_id": "root1", "agent_path": "/root/review", "agent_nickname": "Hume"}}}}},
        {"timestamp": "2026-12-28T04:04:43Z", "type": "event_msg", "payload": {"type": "task_started"}},
    ]
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "rollout-sub.jsonl"
        f.write_text("\n".join(json.dumps(x) for x in lines))
        s = collect.parse_codex_rollout(f)
    assert s["subagent"] is True and s["parent_id"] == "root1"
    assert s["nickname"] == "Hume" and s["last_event"] == "task_started"


def test_find_todo_docs_first():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "docs").mkdir()
        (root / "docs" / "TODO.md").write_text("- [x] a\n- [ ] b\n")
        (root / "TODO.md").write_text("- [ ] root\n")
        assert collect.find_todo(root) == root / "docs" / "TODO.md"
        assert collect.load_todo(root)["pct"] == 50


def test_load_todo_empty_path_is_empty_even_if_cwd_has_todo():
    assert collect.load_todo(Path("."))["file"] is None
    assert collect.load_todo(Path(""))["file"] is None


def test_projects_with_todo_lists_only_listed_repos():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        (docs / "has").mkdir()
        (docs / "has" / "docs").mkdir()
        (docs / "has" / "docs" / "TODO.md").write_text("- [ ] a\n")
        (docs / "hasnot").mkdir()
        (docs / "file.txt").write_text("x")
        # hidden dirs (relocation leftovers) must not become TODO-only project cards
        (docs / ".relocation-leftover" / "docs").mkdir(parents=True)
        (docs / ".relocation-leftover" / "docs" / "TODO.md").write_text("- [ ] a\n")
        assert collect.projects_with_todo(docs) == [docs / "has"]


TEMPLATE = Path(collect.__file__).with_name('template.html')


def snapshot(root):
    with patch.multiple(collect, HERMES_HOME=root, CODEX_HOME=root, DOCS_DIR=root):
        return collect.build_status()


def test_reserved_path():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / 'a?#%'
        root.mkdir()
        (Path(d) / 'a').touch()
        with closing(sqlite3.connect(root / 'state.db')) as db:
            db.execute('pragma user_version=42')
        with collect._connect_ro(root / 'state.db') as con:
            assert con.execute('pragma user_version').fetchone() == (42,)


def test_wal_fallback():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / 'state.db'
        connect = sqlite3.connect
        with closing(connect(path)) as db:
            db.execute('create table t(x)')
            db.execute('pragma journal_mode=wal').fetchone()
            db.execute('insert into t values (42)')
            db.commit()
            with patch.object(subprocess, 'run', side_effect=OSError('no clone')), \
                    patch.object(collect, 'HOME', Path(d)):
                with collect._connect_ro(path) as con:
                    private = Path(con.execute('pragma database_list').fetchone()[2])
                    assert private.parent.parent.samefile(Path(d)/'Library/Caches/agent-dashboard/scratch')
                    assert con.execute('select x from t').fetchone() == (42,)
                assert not private.parent.exists()


def committed(db):
    db.execute('''create table sessions(id,source,title,display_name,git_repo_root,cwd,
        last_activity_at,started_at,last_activity_description,end_reason,message_count,model)''')
    db.execute('pragma journal_mode=wal').fetchone()
    db.execute('insert into sessions(id,started_at) values (42,?)', (collect.time.time(),))
    db.commit()


def test_rollback_spill():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root/'state.db'
        with closing(sqlite3.connect(path)) as db:
            committed(db)
            assert db.execute('pragma journal_mode=delete').fetchone() == ('delete',)
            db.execute('pragma cache_size=5')
            db.execute('pragma cache_spill=5')
            db.executemany('insert into sessions(id,started_at,title) values (?,?,?)',
                           ((i, collect.time.time(), 'x'*3000) for i in range(100, 400)))
            db.commit()
            original = path.read_bytes()
            db.execute('update sessions set started_at=1234567890.5 where id >= 100')
            assert (root/'state.db-journal').exists() and path.read_bytes() != original
            with redirect_stderr(io.StringIO()) as err:
                status = snapshot(root)
            assert not status['totals']['hermes_sessions'], status['totals']
            assert str(path) in str(status['errors']) and 'unstable' in err.getvalue()
            db.rollback()
            assert snapshot(root)['totals']['hermes_sessions'] == 301


def test_missing_shm():
    check_source(False)


def test_stale_shm():
    check_source(True)


def check_source(stale):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)/'source'
        root.mkdir()
        with closing(sqlite3.connect(Path(d)/'state.db')) as db:
            committed(db)
            for name in ('state.db', 'state.db-wal'):
                shutil.copyfile(Path(d)/name, root/name)
        if stale:
            (root/'state.db-shm').write_bytes(bytes(32768))
        def entries():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes() if p != root else None)
                    for p in [root, *root.iterdir()]}
        before = entries()
        assert snapshot(root)['totals']['hermes_sessions'] == 1
        assert entries() == before


def test_wal_appears():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d)/'state.db'
        with closing(sqlite3.connect(path)) as db:
            committed(db)
            assert db.execute('pragma wal_checkpoint(truncate)').fetchone()[0] == 0
        for suffix in ('-wal', '-shm'):
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        signature = collect._signature
        with closing(sqlite3.connect(path)) as writer:
            def commit(files):
                result = signature(files)
                if len(result) == 1:
                    writer.execute('insert into sessions(id,started_at) values (43,?)', (collect.time.time(),))
                    writer.commit()
                return result
            with patch.object(collect, '_signature', commit):
                status = snapshot(Path(d))
            assert writer.total_changes == 1
            assert status['totals']['hermes_sessions'] == 2 or str(path) in str(status['errors'])


def test_checkpoint_copy():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = root/'state.db'
        real = path.resolve()  # collector resolves; TMPDIR may be a /var -> /private/var symlink
        connect, copy = sqlite3.connect, shutil.copyfile
        with closing(connect(path)) as db:
            committed(db)
            attempts = []
            def checkpoint(src, dst):
                copy(src, dst)
                if Path(src).resolve() == real:
                    attempts.append(src)
                    if len(attempts) == 1:
                        assert db.execute('pragma wal_checkpoint(truncate)').fetchone()[0] == 0
            def churn(src, dst):
                copy(src, dst)
                if Path(src).resolve() == real:
                    attempts.append(src)
                    db.execute('insert into sessions(id) values (99)')
                    db.commit()
            with patch.object(subprocess, 'run', side_effect=OSError), patch.object(shutil, 'copyfile', checkpoint):
                status = snapshot(root)
                assert status['totals']['hermes_sessions'] == 1 and not status['errors']
                attempts.clear()
                err = io.StringIO()
                with patch.object(shutil, 'copyfile', churn), redirect_stderr(err):
                    status = snapshot(root)
                assert len(attempts) == 3 and not status['totals']['hermes_sessions']
                assert 'unstable' in err.getvalue() and str(path) in str(status['errors'])


def test_protected_tmpdir():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        protected = root/'.codex'
        protected.mkdir()
        (root/'state.db').write_bytes(b'bad database')
        copy = shutil.copyfile
        def check(src, dst):
            assert protected.resolve() not in Path(dst).resolve().parents
            return copy(src, dst)
        with patch.dict(os.environ, TMPDIR=str(protected)), patch.object(tempfile, 'tempdir', str(protected)), \
                patch.object(collect, 'CODEX_HOME', protected), patch.object(shutil, 'copyfile', check):
            errors = []
            collect.load_hermes(root, 0, errors)
            assert errors


def test_tmpdir_cli():
    with tempfile.TemporaryDirectory() as d:
        home = Path(d)
        source, protected, loop = home/'.hermes', home/'.codex', home/'loop'
        source.mkdir()
        protected.mkdir()
        loop.symlink_to(loop)
        (home/'template.html').write_text('test')
        (source/'state.db').write_bytes(b'bad database')
        stamp = protected.stat().st_mtime_ns
        for tmp in (loop, protected):
            subprocess.run([sys.executable, collect.__file__, '--out-dir', d], check=True,
                           env=dict(os.environ, HOME=d, TMPDIR=str(tmp)))
            assert protected.stat().st_mtime_ns == stamp and not list(protected.iterdir())
            assert loop.is_symlink() and 'state.db' in str(json.loads((home/'status.json').read_text())['errors'])
            assert (home/'Library/Caches/agent-dashboard/scratch').stat().st_mode & 0o777 == 0o700


def test_protected_scratch_parent():
    with tempfile.TemporaryDirectory() as d:
        home = Path(d)
        root = home/'.hermes'
        root.mkdir()
        (home/'Library').symlink_to(root)
        with closing(sqlite3.connect(root/'state.db')) as db:
            committed(db)
        with patch.object(collect, 'HOME', home), redirect_stderr(io.StringIO()) as err:
            status = snapshot(root)
        assert 'state.db' in str(status['errors']) and 'state.db' in err.getvalue()
        assert not (root/'Caches').exists()


def test_discovery_errors():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        with closing(sqlite3.connect(root/'state.db')) as db:
            committed(db)
        profiles = root/'profiles'
        invalid = profiles/'bad'/'state.db'
        invalid.mkdir(parents=True)
        for target in (invalid, profiles):
            err = io.StringIO()
            if target == profiles:
                profiles.chmod(0)
            try:
                with redirect_stderr(err), patch.multiple(collect, HERMES_HOME=root,
                                                           CODEX_HOME=root/'c', DOCS_DIR=root/'docs'):
                    status = collect.build_status()
            finally:
                profiles.chmod(0o700)
            assert status['totals']['hermes_sessions'] == 1
            assert str(target) in str(status['errors']) and str(target) in err.getvalue()


def test_unreadable():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'state.db').write_bytes(b'bad database')
        assert 'state.db' in str(snapshot(Path(d))['errors'])


def refused(root, out):
    err = io.StringIO()
    with patch.multiple(collect, HERMES_HOME=root/'h', CODEX_HOME=root/'c', DOCS_DIR=root), redirect_stderr(err):
        try:
            collect.main(['--out-dir', str(out)])
        except SystemExit as exc:
            return bool(exc.code and 'refus' in err.getvalue().lower())
    return False


def test_output_links():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root/'template.html').write_text('test')
        target = root/'target'
        results = []
        for name, link in [('status.json', os.symlink), ('dashboard.html', os.link)]:
            target.write_text('keep')
            out = root/name
            out.unlink(missing_ok=True)
            link(target, out)
            results.append(refused(root, root) and target.read_text() == 'keep')
            out.unlink()
        assert all(results)


def test_protected_output():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        results = []
        for name in ('h', 'c'):
            out = root/name/'nested'
            out.mkdir(parents=True)
            (out/'template.html').write_text('test')
            alias = root/(name+'link')
            alias.symlink_to(out)
            results.append(refused(root, alias) and not (out/'status.json').exists())
        assert all(results)


def test_alternate_case():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root/'h').mkdir()
        if not (root/'H').exists():
            (root/'H').symlink_to(root/'h')
        (root/'H'/'template.html').write_text('test')
        assert refused(root, root/'H')


def test_output_swap():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        out, protected = root/'out', root/'c'
        for p in (out, protected):
            p.mkdir()
            (p/'template.html').write_text('test')
        def swap(days):
            out.rename(root/'saved')
            out.symlink_to(protected)
            return build(days)
        build = collect.build_status
        with patch.object(collect, 'build_status', swap):
            refused(root, out)
        assert sorted(p.name for p in protected.iterdir()) == ['template.html']


def test_template_link():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root/'template.html').symlink_to(TEMPLATE)
        outputs = (root/'status.json', root/'dashboard.html')
        for output in outputs:
            output.write_text('unchanged')
        result = subprocess.run([sys.executable, collect.__file__, '--out-dir', d],
                                env=dict(os.environ, HOME=d), capture_output=True, text=True)
        assert result.returncode != 0 and 'Traceback' not in result.stderr, result.stderr
        assert 'Refusing' in result.stderr and 'template.html' in result.stderr
        assert all(output.read_text() == 'unchanged' for output in outputs)


def test_timestamp_cli():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        sessions = root/'.codex'/'sessions'
        sessions.mkdir(parents=True)
        shutil.copyfile(TEMPLATE, root/'template.html')
        for name, stamp in [('good', collect.iso(collect.time.time())), ('bad','9999-12-31T23:59:59-23:59')]:
            f = sessions/(name+'.jsonl')
            f.write_text(json.dumps({'type':'session_meta','timestamp':stamp,'payload':{'id':name}}))
        subprocess.run([sys.executable, collect.__file__, '--out-dir', d], env=dict(os.environ, HOME=d), check=True)
        status = json.loads((root/'status.json').read_text())
        rows = {s['id']:s for s in status['projects'][0]['codex']}
        assert set(rows) == {'good','bad'} and status['totals']['codex_sessions'] == 2
        assert rows['bad']['last_at'] == rows['bad']['started_at'] == collect.iso(f.stat().st_mtime)


def test_malformed():
    with tempfile.TemporaryDirectory() as d:
        sessions = Path(d)/'sessions'
        sessions.mkdir()
        rows = [None, {'type':'session_meta','payload':[1]},
                {'type':'session_meta','payload':{'id':'ok','cwd':[1]}},
                {'type':'token_usage_record','payload':{'usage':{'total_tokens':'bad'}}},
                {'type':'event_msg','payload':{'type':'token_count','info':[1]}},
                {'type':'token_usage_record','payload':{'usage':{'total_tokens':13}}}]
        (sessions/'x.jsonl').write_text('\n'.join(map(json.dumps, rows)))
        s = snapshot(Path(d))['projects'][0]['codex'][0]
        assert s['cwd'] == '' and s['tokens'] == 13


def test_running():
    with tempfile.TemporaryDirectory() as d:
        sessions = Path(d)/'sessions'
        sessions.mkdir()
        now = collect.time.time()
        for name in ('fresh','stale','aborted'):
            f = sessions/(name+'.jsonl')
            events = ['task_started'] + (['turn_aborted'] if name == 'aborted' else [])
            rows = [{'type':'session_meta','payload':{'id':name}}]
            rows.extend({'timestamp':collect.iso(now),'type':'event_msg','payload':{'type':e}} for e in events)
            f.write_text('\n'.join(map(json.dumps, rows)))
            if name == 'stale':
                os.utime(f, (now-901, now-901))
        states = {s['id']:s['state'] for s in snapshot(Path(d))['projects'][0]['codex']}
        assert states == {'fresh':'running','stale':'open','aborted':'done'}, states


def test_format_last_action_single_line_and_cap():
    a = collect.format_last_action("  line one\n\nline two\tthree  ", "assistant")
    assert a == "assistant: line one line two three"
    long = collect.format_last_action("x" * 300, "tool")
    assert len(long) == collect.LAST_ACTION_MAX == 140 and long.endswith("…") and long.startswith("tool: xxx")
    assert collect.format_last_action("   \n ", "assistant") == ""


def test_running_hermes_last_action():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        now = collect.time.time() + 1
        with closing(sqlite3.connect(root / 'state.db')) as db:
            db.execute('''create table sessions(id,source,title,display_name,git_repo_root,cwd,
                last_activity_at,started_at,last_activity_description,end_reason,message_count,model)''')
            db.execute('create table messages(id integer primary key, session_id, role, content, timestamp)')
            db.executemany('insert into sessions(id, started_at, last_activity_at, end_reason) values (?,?,?,?)',
                           [('run', now - 30, now, None), ('empty', now - 30, now, None),
                            ('closed', now - 30, now, 'agent_close')])
            db.executemany('insert into messages(session_id, role, content, timestamp) values (?,?,?,?)', [
                ('run', 'user', 'old question', now - 20),
                ('run', 'assistant', 'working on\n the fix ', now - 5),
                ('run', 'assistant', '   ', now - 1),
                ('closed', 'assistant', 'finished', now - 5),
            ])
            db.commit()
        with patch.multiple(collect, HERMES_HOME=root, CODEX_HOME=root / 'c', DOCS_DIR=root / 'docs'):
            status = collect.build_status(now=now)
        rows = {s['id']: s for p in status['projects'] for s in p['hermes']}
        run, empty, closed = rows['run'], rows['empty'], rows['closed']
        assert run['state'] == 'running'
        assert run['last_action'] == 'assistant: working on the fix'
        assert run['last_action_at'] == collect.iso(now - 5)
        assert empty['state'] == 'running' and empty['last_action'] == '' and empty['last_action_at'] is None
        for s in (closed,):
            assert 'last_action' not in s and 'last_action_at' not in s
        for p in status['projects']:
            for h in p['hermes'] + p['codex']:
                assert (h['state'] == 'running') == ('last_action' in h and 'last_action_at' in h)


def test_running_codex_last_action():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        sessions = root / 'sessions'
        sessions.mkdir()
        now = collect.time.time() + 1
        stamp = collect.iso(now)
        meta = {'timestamp': stamp, 'type': 'session_meta', 'payload': {'id': 'crun'}}
        started = {'timestamp': stamp, 'type': 'event_msg', 'payload': {'type': 'task_started'}}
        assistant = {'timestamp': stamp, 'type': 'response_item',
                     'payload': {'type': 'message', 'role': 'assistant',
                                 'content': [{'type': 'output_text', 'text': 'checking\nthe diff'}]}}
        tool = {'timestamp': stamp, 'type': 'response_item',
                'payload': {'type': 'function_call', 'namespace': 'clock', 'name': 'sleep', 'arguments': '{}'}}
        complete = {'timestamp': stamp, 'type': 'event_msg', 'payload': {'type': 'task_complete'}}
        fixtures = {
            'crun': [meta, started, assistant, tool],
            'cmsg': [{**meta, 'payload': {'id': 'cmsg'}}, started, assistant],
            'cempty': [{**meta, 'payload': {'id': 'cempty'}}, started],
            'cdone': [{**meta, 'payload': {'id': 'cdone'}}, started, tool, complete],
        }
        for name, rows in fixtures.items():
            (sessions / (name + '.jsonl')).write_text('\n'.join(map(json.dumps, rows)))
        with patch.multiple(collect, HERMES_HOME=root / 'h', CODEX_HOME=root, DOCS_DIR=root / 'docs'):
            status = collect.build_status(now=now)
        rows = {s['id']: s for p in status['projects'] for s in p['codex']}
        assert rows['crun']['state'] == 'running'
        assert rows['crun']['last_action'] == 'tool: clock.sleep'
        assert rows['crun']['last_action_at'] == stamp
        assert rows['cmsg']['last_action'] == 'checking the diff'
        assert rows['cempty']['state'] == 'running' and rows['cempty']['last_action'] == '' and rows['cempty']['last_action_at'] is None
        assert 'last_action' not in rows['cdone'] and 'last_action_at' not in rows['cdone']


def test_exact_total():
    with tempfile.TemporaryDirectory() as d:
        with closing(sqlite3.connect(Path(d)/'state.db')) as db:
            db.execute('''create table sessions(id,source,title,display_name,git_repo_root,cwd,
                last_activity_at,started_at,last_activity_description,end_reason,message_count,model)''')
            db.executemany('insert into sessions(id,started_at) values (?,?)',
                           [(i, collect.time.time()) for i in range(205)])
            db.commit()
        status = snapshot(Path(d))
        card = status['projects'][0]
        assert status['totals']['hermes_sessions'] == card['hermes_total'] == 205
        assert len(card['hermes']) == 12


def test_embed():
    data = {'hermes':[{'title':'<!-- <script> hello </script>'}]}
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    payload = html.split('application/json">')[1].split('</script>')[0]
    assert '<' not in payload and json.loads(payload) == data


def test_partial_sources():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        sessions = root/'sessions'
        blocked = sessions/'blocked'
        blocked.mkdir(parents=True)
        bad = sessions/'bad.jsonl'
        for file in (bad, sessions/'good.jsonl', blocked/'hidden.jsonl'):
            file.write_text('{"type":"session_meta","payload":{"id":"ok"}}')
        docs = root/'Documents'
        todo = docs/'project'/'TODO.md'
        todo.parent.mkdir(parents=True)
        (todo.parent/'.git').mkdir()
        todo.write_text('- [x] one\n- [ ] two')
        err = io.StringIO()
        targets = (bad, blocked, todo)
        try:
            for path in targets:
                path.chmod(0)
            with redirect_stderr(err), patch.multiple(collect, HERMES_HOME=root/'h', CODEX_HOME=root, DOCS_DIR=docs):
                status = collect.build_status()
        finally:
            for path in targets:
                path.chmod(0o700)
        assert status['totals']['codex_sessions'] == 1
        assert len(status['errors']) == 3, status['errors']
        td, = [p['todo'] for p in status['projects'] if p['name'] == 'project']
        assert td['unreadable'] and td['file'] is None and td['done'] == td['total'] == 0
        for path in targets:
            assert any(str(path) in msg and msg in err.getvalue() for msg in status['errors'])


def fixture_status(root, bad):
    err = io.StringIO()
    with redirect_stderr(err), patch.multiple(collect, HERMES_HOME=root/'h', CODEX_HOME=root,
                                             DOCS_DIR=root/'Documents'):
        status = collect.build_status()
    assert any(str(bad) in msg and msg in err.getvalue() for msg in status['errors']), bad
    return status


def check_todo_layout(kind):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        repo = root/'Documents'/'repo'
        link = repo/'docs'/'TODO.md'
        link.parent.mkdir(parents=True)
        (repo/'.git').mkdir()
        fallback = repo/'TODO.md'
        fallback.write_text('- [x] fallback\n- [ ] left')
        if kind == 'docs-file':
            link.parent.rmdir()
            link.parent.touch()
        elif kind == 'directory':
            link.mkdir()
        elif kind == 'readable':
            (repo/'list').write_text('- [x] one\n- [x] two')
            link.symlink_to('../list')
        else:
            link.symlink_to(kind)
        if kind in ('readable', 'docs-file'):
            with patch.multiple(collect, HERMES_HOME=root/'h', CODEX_HOME=root, DOCS_DIR=repo.parent):
                status = collect.build_status()
            assert not status['errors'], status['errors']
        else:
            status = fixture_status(root, link)
        project, = status['projects']
        td = project['todo']
        selected = link if kind == 'readable' else fallback
        assert td['file'] and Path(td['file']).resolve() == selected.resolve(), td
        assert (td['done'], td['total']) == (2 if kind == 'readable' else 1, 2)


def test_todo_readable_link():
    check_todo_layout('readable')


def test_todo_dangling():
    check_todo_layout('missing')


def test_todo_hardlinked_relative_symlinks():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        repo = root/'Documents'/'repo'
        link = repo/'docs'/'TODO.md'
        link.parent.mkdir(parents=True)
        (repo/'.git').mkdir()
        (repo/'list').write_text('- [x] done\n')
        link.symlink_to('list')
        fallback = repo/'TODO.md'
        os.link(link, fallback, follow_symlinks=False)
        project, = fixture_status(root, link)['projects']
        td = project['todo']
        assert td['file'] == str(fallback), td
        assert (td['done'], td['total']) == (1, 1)


def test_todo_loop():
    check_todo_layout('TODO.md')


def test_todo_directory():
    check_todo_layout('directory')


def test_docs_file():
    check_todo_layout('docs-file')


def test_codex_link_dir():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        normal = root/'sessions'/'normal'
        normal.mkdir(parents=True)
        for folder in (normal, root):
            (folder/'rollout.jsonl').write_text('{"type":"session_meta","payload":{"id":"ok"}}')
        link = normal.parent/'linked'
        link.symlink_to(root)
        assert fixture_status(root, link)['totals']['codex_sessions'] == 1


def check_codex_entry(kind):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        sessions = root/'sessions'
        sessions.mkdir()
        good = sessions/'good.jsonl'
        good.write_text('{"type":"session_meta","payload":{"id":"ok"}}')
        bad = sessions/'rollout-x.jsonl'
        if kind == 'denied':
            bad = sessions/'2026'
            target = root/'blocked'/'date'
            target.mkdir(parents=True)
            bad.symlink_to(target)
            target.parent.chmod(0)
        else:
            bad.mkdir()
            if kind == 'populated':
                shutil.copyfile(good, bad/'nested.jsonl')
        try:
            status = fixture_status(root, bad)
            assert status['totals']['codex_sessions'] == 1
            assert status['projects'][0]['codex'][0]['id'] == 'ok'
        finally:
            if kind == 'denied':
                target.parent.chmod(0o700)


def test_codex_denied_link():
    check_codex_entry('denied')


def test_empty_rollout_directory():
    check_codex_entry('empty')


def test_populated_rollout_directory():
    check_codex_entry('populated')


def test_rollout_fifo():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        fifo = root/'.codex'/'sessions'/'rollout.jsonl'
        fifo.parent.mkdir(parents=True)
        os.mkfifo(fifo)
        shutil.copyfile(TEMPLATE, root/'template.html')
        result = subprocess.run([sys.executable, collect.__file__, '--out-dir', d],
                                env=dict(os.environ, HOME=d), capture_output=True, text=True, timeout=3)
        errors = json.loads((root/'status.json').read_text())['errors']
        assert any(str(fifo) in msg and msg in result.stderr for msg in errors)
        with patch('builtins.open', wraps=open) as opened, patch('os.open', wraps=os.open) as raw:
            assert not collect.load_codex(fifo.parent.parent, 0, [])
        for call in opened.call_args_list + raw.call_args_list:
            assert Path(call.args[0]).resolve() != fifo.resolve(), call


def test_denied_git_metadata():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        repo = root/'Documents'/'repo'
        repo.mkdir(parents=True)
        (repo/'TODO.md').write_text('- [ ] item')
        exists = Path.exists

        def checked(path):
            if path == repo/'.git':
                raise PermissionError(str(path))
            return exists(path)

        with patch.object(Path, 'exists', checked), patch.multiple(collect, HERMES_HOME=root/'h',
                                                                  CODEX_HOME=root, DOCS_DIR=repo.parent):
            assert not collect.build_status()['projects']


def test_linked_db_wal():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        target = root/'real.db'
        (root/'state.db').symlink_to(target)
        with closing(sqlite3.connect(target)) as db:
            committed(db)
            rows = collect.load_hermes(root, 0)
            assert [(s['profile'], s['id']) for s in rows] == [('default', 42)]


def test_loop_cwd():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        loop = root/'loop'
        loop.symlink_to(loop)
        shutil.copyfile(TEMPLATE, root/'template.html')
        (root/'h').mkdir()
        with closing(sqlite3.connect(root/'h'/'state.db')) as db:
            committed(db)
            db.execute('update sessions set cwd=?', (str(loop),))
            db.commit()
        with patch.multiple(collect, HERMES_HOME=root/'h', CODEX_HOME=root/'c', DOCS_DIR=root/'docs'):
            collect.main(['--out-dir', d])
        status = json.loads((root/'status.json').read_text())
        project, = status['projects']
        assert not status['errors'] and project['name'] == '(no project)' and project['hermes'][0]['id'] == 42


def test_invalid_inputs():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        template = root/'template.html'
        template.mkdir()
        for case in ('missing', 'directory', 'decode'):
            if case == 'decode':
                template.rmdir()
                template.write_bytes(b'\xff')
            out = root/'missing' if case == 'missing' else root
            result = subprocess.run([sys.executable, collect.__file__, '--out-dir', out],
                                    env=dict(os.environ, HOME=d), capture_output=True, text=True)
            assert result.returncode and 'Refusing' in result.stderr and 'Traceback' not in result.stderr, result.stderr
            assert ('missing' if case == 'missing' else 'template.html') in result.stderr
            assert not any((root/name).exists() for name in ('status.json', 'dashboard.html'))


def test_todo_past_cap():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'TODO.md').write_text('- [x] done\n' * 500 + '- [ ] next\n')
        td = collect.load_todo(Path(d))
        assert (td['total'], td['open'], len(td['items'])) == (501, 1, 500)
        assert td['items_truncated'] is True and td['first_open'] == 'next'


def test_todo_case_tie():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        lower, upper = root / 'todo-plan.md', root / 'Todo-plan.md'
        lower.touch()
        upper.touch()
        # Force reverse enumeration even on case-insensitive volumes.
        with patch.object(Path, 'iterdir', lambda p: iter([lower, upper] if p == root else [])):
            assert collect.find_todo(root).name == upper.name


def test_hermes_blank_latest():
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('create table messages(id, session_id, role, content, timestamp)')
        db.executemany("insert into messages values (?, 1, 'user', ?, ?)",
                       [(1, 'real', 100), (2, '\t\n', 200)])
        assert collect.hermes_last_action(db, 1) == ('user: real', collect.iso(100))


def test_template():
    if shutil.which('node') is None:
        print('SKIP test_template: Node.js not found')
        raise unittest.SkipTest('Node.js not found')
    data = {
        'generated_at': '2026-01-02T03:04:05+00:00',
        'window_days': 7,
        'errors': [],
        'totals': {'projects': 2, 'hermes_sessions': 1, 'codex_sessions': 0,
                   'running': 0, 'todo_done': 1, 'todo_total': 2},
        'projects': [
            {'name': 'alpha <zz>', 'path': '/tmp/alpha', 'running': 0,
             'icon': 'data:image/svg+xml;base64,PHN2Zy8+',
             'repo': 'https://github.com/piskooooo/alpha',
             'site': 'https://alpha.example',
             'last_at': '2026-01-02T03:00:00+00:00', 'hermes_total': 1, 'codex_total': 0,
             'todo': {'file': '/tmp/alpha/docs/TODO.md', 'done': 1, 'open': 1, 'total': 2,
                      'pct': 50, 'first_open': 'open thing', 'items_truncated': False,
                      'items': [{'done': True, 'text': 'done thing'},
                                {'done': False, 'text': 'open thing'}]},
             'hermes': [{'id': 'h1', 'harness': 'hermes', 'profile': 'default', 'source': 'chat',
                         'title': 'hello <script>', 'path': '/tmp/alpha',
                         'last_at': '2026-01-02T03:00:00+00:00', 'state': 'closed',
                         'message_count': 2, 'model': 'm'}],
             'codex': []},
            {'name': 'beta', 'path': '/tmp/beta', 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0,
             'todo': {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
                      'first_open': None, 'items_truncated': False, 'items': []},
             'hermes': [], 'codex': []},
            {'name': 'gamma', 'path': '/tmp/gamma', 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0,
             'todo': {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
                      'first_open': None, 'items_truncated': False, 'items': [], 'unreadable': True},
             'hermes': [], 'codex': []},
            {'name': 'delta', 'path': '/tmp/delta', 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0,
             'todo': {'file': '/tmp/delta/docs/TODO.md', 'done': 0, 'open': 0, 'total': 0,
                      'pct': None, 'first_open': None, 'items_truncated': False, 'items': []},
             'hermes': [], 'codex': []},
        ],
    }
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    script = html.split('<script>')[1].split('</script>')[0]
    js = '''const nodes = {'status-data':{textContent:process.argv[1]}};
    function el(id){return {id, textContent:'', innerHTML:'', hidden:false, scrollTop:0,
      addEventListener(){}, querySelectorAll(){return [];}, querySelector(){return null;},
      classList:{add(){},remove(){},toggle(){},contains(){return false;}}};}
    const document = {getElementById:id => nodes[id] ??= el(id), addEventListener(){}};
    document.getElementById('listFilter').value = 'all';
    document.getElementById('sort').value = 'recent';
    const window = {scrollY:0, scrollTo(){}};
    const location = {pathname:'/'};
    const setInterval = () => 0;
    const fetch = () => Promise.reject(new Error('no network'));''' + script + '''
    const D = JSON.parse(process.argv[1]);
    const det = {};
    for (const p of buildProjects(D).projects) det[p.name] = detailHtml(p);
    const sp=[{name:'scratchy', path:'/private/tmp/x', running:0, last_at:null, windowDays:7,
      hermes_total:0, codex_total:0, hermes:[], codex:[], primary:[], subs:[],
      todo:{file:null,done:0,open:0,total:0,pct:null,items:[],first_open:null,items_truncated:false}}];
    const scratch = {tile: scratchTileHtml(sp,{running:0}), detail: scratchDetailHtml(sp,{running:0})};
    const bad=[Object.assign({}, sp[0], {icon:{}})];
    scratch.bad = scratchDetailHtml(bad,{running:0});
    histData=[{date:'2026-01-01',projects:{'alpha <zz>':{sessions:3,pct:50}}},{date:'2026-01-02',projects:{'alpha <zz>':{sessions:1,pct:50}}}];
    scratch.spark = sparkHtml({name:'alpha <zz>'});
    scratch.emojiOverride = emojiFor({name:'x', emoji:'🦄'});
    scratch.label = displayName({name:'x', label:'Renamed'});
    scratch.capped = todoList({file:'/tmp/x/docs/TODO.md', done:2, open:1, total:3, pct:66,
      first_open:'deep open item', items_truncated:true,
      items:[{done:true,text:'closed one'},{done:true,text:'closed two'}]});
    console.log(JSON.stringify({nodes, det, scratch}));'''
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    nodes, det, scratch = out['nodes'], out['det'], out['scratch']
    grid = nodes['grid']['innerHTML']
    assert 'alpha &lt;zz&gt;' in grid and '50%' in grid
    assert 'open thing' in det['alpha <zz>']
    assert '<zz>' not in grid and '<script>' not in grid
    tiles = grid.split('<button')[1:]
    tile = {k: next(t for t in tiles if f'data-key="{k}"' in t)
            for k in ('/tmp/alpha', '/tmp/beta', '/tmp/gamma', '/tmp/delta')}
    assert '50%' in tile['/tmp/alpha'] and 'no list' not in tile['/tmp/alpha']
    assert 'tstat pct' in tile['/tmp/alpha'] and 'tstat pct' not in tile['/tmp/beta']
    assert 'class="csite" href="https://alpha.example"' in det['alpha <zz>'] and 'csite' not in det['beta']
    data['projects'][0]['site'] = 'https://256.256.256.256/'
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    assert 'csite' not in out['det']['alpha <zz>']
    data['projects'][0]['group'] = 'Alpha'
    data['projects'][1]['pin'] = 0
    out2 = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    g2 = out2['nodes']['grid']['innerHTML']
    assert 'class="pin"' in g2 and '>Pinned<' in g2 and '>Alpha<' in g2
    assert g2.index('>Pinned<') < g2.index('>Alpha<')
    assert 'v pct' in det['alpha <zz>']
    assert '<img class="ico" src="data:image/svg+xml;base64,PHN2Zy8+"' in tile['/tmp/alpha']
    assert 'class="ico"' not in tile['/tmp/beta']
    assert '<span class="ico emo"' in tile['/tmp/beta'] and 'class="cico emo"' in det['beta']
    assert 'class="cico emo"' not in det['alpha <zz>']
    assert '<span class="ico emo"' in scratch['tile'] and '<span class="cico emo"' in scratch['detail']
    assert '<span class="sico emo"' in scratch['detail']
    assert '<span class="sico emo"' in scratch['bad'] and '<img class="sico"' not in scratch['bad']
    assert 'deep open item' in scratch['capped']
    assert 'sbar' in scratch['spark'] and 'alpha <zz>' not in scratch['spark']
    assert scratch['emojiOverride'] == '🦄' and scratch['label'] == 'Renamed'
    assert 'class="cico"' in det['alpha <zz>'] and 'class="cico"' not in det['beta']
    assert '<a class="crepo" href="https://github.com/piskooooo/alpha" target="_blank" rel="noopener">' in det['alpha <zz>']
    assert 'crepo' not in det['beta'] and 'github.com' not in det['beta']
    data['projects'][0]['repo'] = 'javascript:alert(1)'
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    assert 'crepo' not in out['det']['alpha <zz>']
    data['projects'][0]['repo'] = 'https://github.com/owner/..'
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    assert 'crepo' not in out['det']['alpha <zz>']
    assert 'no list' in tile['/tmp/beta'] and 'no checkboxes' not in tile['/tmp/beta']
    assert 'unreadable' in tile['/tmp/gamma'] and 'no list' not in tile['/tmp/gamma']
    assert 'no checkboxes' in tile['/tmp/delta'] and 'no list' not in tile['/tmp/delta']
    assert det['gamma'].count('unreadable TODO') == 1
    assert det['beta'].count('no checklist file found') == 1
    assert det['delta'].count('list has no checkboxes') == 1
    assert 'unreadable TODO' not in det['beta'] and 'no checklist file found' not in det['gamma']
    assert not nodes.get('errors', {}).get('innerHTML')
    data['errors'] = ['<bad>', 'a&b']
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    err = out['nodes']['errors']['innerHTML']
    assert 'Incomplete snapshot — 2' in err and '&lt;bad&gt;' in err and 'a&amp;b' in err


def test_find_icon_prefers_standard_names_and_skips_third_party():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        (base / 'public' / 'assets' / 'projects' / 'other').mkdir(parents=True)
        (base / 'public' / 'assets' / 'projects' / 'other' / 'other-logo.png').write_bytes(b'x' * 10)
        (base / 'public' / 'assets' / 'realtor-logo.png').write_bytes(b'y' * 10)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        found = collect.find_icon(base)
        assert found is not None and found.name == 'favicon.svg'
        uri = collect.load_icon(base)
        assert uri and uri.startswith('data:image/svg+xml;base64,')
        assert uri.count('base64,') == 1  # only the selected icon is encoded
        assert collect.load_icon(base) == uri


def test_find_icon_skips_oversized_and_third_party_only():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        (base / 'public').mkdir()
        (base / 'public' / 'big-logo.png').write_bytes(b'0' * (collect.ICON_MAX_BYTES + 1))
        assert collect.find_icon(base) is None
        (base / 'public' / 'realtor-logo.png').write_bytes(b'x' * 100)
        assert collect.find_icon(base) is None
        (base / 'public' / 'logo.png').write_bytes(b'x' * 100)
        found = collect.find_icon(base)
        assert found is not None and found.name == 'logo.png'
        assert collect.load_icon(base).startswith('data:image/png;base64,')


def test_find_icon_rejects_symlink_outside_project():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        proj = base / 'proj'
        (proj / 'public').mkdir(parents=True)
        outside = base / 'outside.svg'
        outside.write_text('<svg>secret</svg>')
        (proj / 'public' / 'favicon.svg').symlink_to(outside)
        assert collect.find_icon(proj) is None
        assert collect.load_icon(proj) is None
        (proj / 'logo.png').write_bytes(b'x' * 50)  # local real file still wins
        found = collect.find_icon(proj)
        assert found is not None and found.name == 'logo.png'
        assert collect.load_icon(proj).startswith('data:image/png;base64,')


def test_github_url_normalises_remotes():
    assert collect.github_url('https://github.com/a/b.git') == 'https://github.com/a/b'
    assert collect.github_url('git@github.com:a/b.git') == 'https://github.com/a/b'
    assert collect.github_url('ssh://git@github.com/a/b') == 'https://github.com/a/b'
    assert collect.github_url('https://gitlab.com/a/b') is None
    assert collect.github_url('') is None


def test_load_repo_url_rejects_oversized_config():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'proj'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin',
                        'https://github.com/o/r.git'], check=True)
        assert collect.load_repo_url(repo) == 'https://github.com/o/r'
        (repo / '.git' / 'config').write_text(
            (repo / '.git' / 'config').read_text() + '#\n' * (260 * 1024))
        assert collect.load_repo_url(repo) is None


def test_projects_cfg_pin_order_and_groups():
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / 'projects.json'
        cfg.write_text(json.dumps({'pin': ['b', 'a', 3], 'group': {'a': 'G'}}))
        out = collect.load_projects_cfg(cfg)
        assert out['pin'] == ['b', 'a']
        assert out['group'] == {'a': 'G'}


def test_projects_cfg_overrides():
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / 'projects.json'
        cfg.write_text(json.dumps({'hide': ['candidate', 5], 'rename': {'homebase-crm': 'HomeBase'},
                                   'emoji': {'agent-dashboard': '🤖'}, 'group': {'homebase-crm': 'Fat Cat'}}))
        out = collect.load_projects_cfg(cfg)
        assert out['hide'] == {'candidate'}
        assert out['rename'] == {'homebase-crm': 'HomeBase'}
        assert out['emoji'] == {'agent-dashboard': '🤖'}
        assert out['group'] == {'homebase-crm': 'Fat Cat'}
        assert collect.load_projects_cfg(Path(d) / 'missing.json')['hide'] == set()


def test_record_history_appends_and_bounds():
    with tempfile.TemporaryDirectory() as d:
        hp = Path(d) / 'history.json'
        st = {'generated_at': '2026-12-29T00:00:00+00:00',
              'totals': {'hermes_sessions': 2, 'codex_sessions': 1, 'todo_done': 3, 'todo_total': 4},
              'projects': [{'name': 'a', 'hermes_total': 2, 'codex_total': 1, 'todo': {'pct': 75}}]}
        out = collect.record_history(st, hp)
        assert len(out) == 1 and out[0]['date'] == '2026-12-29' and out[0]['sessions'] == 3
        assert out[0]['projects']['a'] == {'sessions': 3, 'done': 0, 'total': 0, 'pct': 75}
        st2 = dict(st, generated_at='2026-12-30T00:00:00+00:00')
        out2 = collect.record_history(st2, hp)
        assert [d['date'] for d in out2] == ['2026-12-29', '2026-12-30']


def test_record_history_hides_and_keys_by_path():
    with tempfile.TemporaryDirectory() as d:
        hp = Path(d) / 'history.json'
        st = {'generated_at': '2026-12-29T00:00:00+00:00',
              'totals': {'hermes_sessions': 2, 'codex_sessions': 1, 'todo_done': 1, 'todo_total': 2},
              'projects': [{'name': 'candidate', 'path': '/x/candidate', 'hermes_total': 2, 'codex_total': 1,
                            'todo': {'pct': 50}}]}
        collect.record_history(st, hp)
        out = collect.record_history(st, hp, hide={'candidate'})
        assert out[0]['projects'] == {} and out[0]['sessions'] == 0


def test_record_history_drops_legacy_row_when_hidden_counts_unknown():
    with tempfile.TemporaryDirectory() as d:
        hp = Path(d) / 'history.json'
        hp.write_text(json.dumps({'days': {'2026-12-28': {
            'sessions': 10, 'todo_done': 5, 'todo_total': 7,
            'projects': {'/x/candidate': {'sessions': 1, 'pct': 50}}}}}))
        st = {'generated_at': '2026-12-29T00:00:00+00:00',
              'totals': {'hermes_sessions': 0, 'codex_sessions': 0, 'todo_done': 0, 'todo_total': 0},
              'projects': []}
        out = collect.record_history(st, hp, hide={'candidate'})
        assert [d['date'] for d in out] == ['2026-12-29']


def test_load_sites_reads_sites_json():
    sites = collect.load_sites()
    assert isinstance(sites, dict)
    assert sites.get('homebase-crm') == 'https://homebasecrm.com'


def test_valid_site_url_and_load_sites_limits():
    assert collect.valid_site_url('https://review.example:8443/')
    assert collect.valid_site_url('https://review.example?view=done')
    assert not collect.valid_site_url('https://256.256.256.256/')
    assert not collect.valid_site_url('http://example.com/')
    assert not collect.valid_site_url('https://github.com/o/r notaurl')
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        deep = base / 'deep.json'
        deep.write_text('[' * 5000 + ']' * 5000)
        assert collect.load_sites(deep) == {}
        big = base / 'big.json'
        big.write_text('{"a": "https://a.example"}' + ' ' * (collect.SITES_MAX_BYTES + 10))
        assert collect.load_sites(big) == {}
        ok = base / 'ok.json'
        ok.write_text('{"a": "https://a.example", "b": "https://256.256.256.256/", "c": 5}')
        assert collect.load_sites(ok) == {'a': 'https://a.example'}


def test_projects_with_git_includes_repos_without_sessions():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        (docs / 'repo-a' / '.git').mkdir(parents=True)
        (docs / 'repo-a' / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (docs / 'plain').mkdir()
        (docs / '.hidden' / '.git').mkdir(parents=True)
        (docs / '.hidden' / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        names = [p.name for p in collect.projects_with_git(docs)]
        assert names == ['repo-a']


def test_find_icon_prefers_logo_named_after_project_over_template_favicon():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'acme-app'
        (base / 'public').mkdir(parents=True)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        (base / 'public' / 'acme-app-logo.png').write_bytes(b'x' * 50)
        found = collect.find_icon(base)
        assert found is not None and found.name == 'acme-app-logo.png'


def test_projects_with_git_ignores_symlinks_and_stale_gitfiles():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        real = docs / '.hidden-repo'
        (real / '.git').mkdir(parents=True)
        (real / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (docs / 'linked').symlink_to(real)
        stale = docs / 'stale'
        stale.mkdir()
        (stale / '.git').write_text('gitdir: /nonexistent/gitdir\n')
        wt = docs / 'worktree'
        wt.mkdir()
        (docs / 'store.git').mkdir()
        (docs / 'store.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (wt / '.git').write_text('gitdir: ../store.git\n')
        names = sorted(p.name for p in collect.projects_with_git(docs))
        assert names == ['worktree']


def test_gitfile_whitespace_is_literal():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        (docs / 'store.git').mkdir()
        (docs / 'store.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        wt = docs / 'worktree'
        wt.mkdir()
        (wt / '.git').write_text('gitdir: ../store.git\n')
        assert [p.name for p in collect.projects_with_git(docs)] == ['worktree']
        (wt / '.git').write_text('gitdir: ../store.git  \n')  # trailing spaces: literal path, no such dir
        assert collect.projects_with_git(docs) == []


def test_load_icon_falls_back_when_first_candidate_fails_to_read():
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'acme-app'
        (base / 'public').mkdir(parents=True)
        (base / 'public' / 'acme-app-logo.png').write_bytes(b'x' * 10)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        calls = []
        real = collect._read_icon
        def fake(icon, proj):
            calls.append(icon.name)
            return None if len(calls) == 1 else real(icon, proj)
        with mock.patch.object(collect, '_read_icon', fake):
            uri = collect.load_icon(base)
        assert calls[:2] == ['acme-app-logo.png', 'favicon.svg']
        assert uri.startswith('data:image/svg+xml;base64,')


def test_icon_slug_tokens_are_unicode_aware():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'folio'
        (base / 'public').mkdir(parents=True)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        (base / 'public' / '\u00e9folio-logo.png').write_bytes(b'x' * 20)
        (base / 'public' / 'e\u0301folio-logo.png').write_bytes(b'x' * 20)  # decomposed
        (base / 'public' / '\u0130folio-logo.png').write_bytes(b'x' * 20)  # dotted capital I
        found = collect.find_icon(base)
        assert found is not None and found.name == 'favicon.svg'


def test_projects_with_git_requires_a_valid_checkout():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        (docs / 'empty-git' / '.git').mkdir(parents=True)  # no HEAD -> not a checkout
        (docs / 'store' / 'gitdir').mkdir(parents=True)
        (docs / 'nohead' / '.git').parent.mkdir(parents=True)
        (docs / 'nohead' / '.git').write_text('gitdir: ../store/gitdir\n')
        assert collect.projects_with_git(docs) == []
        (docs / 'store' / 'gitdir' / 'HEAD').write_text('ref: refs/heads/main\n')
        assert [p.name for p in collect.projects_with_git(docs)] == ['nohead']


def test_projects_with_git_reports_unreadable_git_dir():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        repo = docs / 'locked'
        (repo / '.git').mkdir(parents=True)
        (repo / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (repo / '.git').chmod(0)
        errors = collect._ErrorList()
        try:
            got = collect.projects_with_git(docs, errors)
        finally:
            (repo / '.git').chmod(0o755)
        assert got == []
        assert len(errors) == 1


def test_read_bounded_never_reads_past_the_limit():
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / 'big'
        f.write_bytes(b'a' * 200000)
        asked = []
        real = os.read
        def spy(fd, n):
            asked.append(n)
            return real(fd, n)
        with mock.patch.object(collect.os, 'read', spy):
            data = collect._read_bounded(f, 100)
        assert len(data) == 101 and sum(asked) <= 101


def test_gitfile_strips_only_terminal_newline_and_rejects_oversize():
    with tempfile.TemporaryDirectory() as d:
        docs = Path(d)
        (docs / 'store.git').mkdir()
        (docs / 'store.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        wt = docs / 'worktree'
        wt.mkdir()
        gfile = wt / '.git'
        gfile.write_text('gitdir: ../store.git\n')
        assert [p.name for p in collect.projects_with_git(docs)] == ['worktree']
        gfile.write_text('gitdir: ../store.git\n \n')
        assert collect.projects_with_git(docs) == []
        gfile.write_text('gitdir: ../store.git\r \n')
        assert collect.projects_with_git(docs) == []
        gfile.write_text('gitdir: ../store.git\n' + 'x' * (collect.GITFILE_MAX_BYTES + 10))
        assert collect.projects_with_git(docs) == []


def test_unreadable_identity_is_structured_not_message_suffix():
    errors = collect._ErrorList()
    exc = PermissionError(13, 'Permission denied')
    collect._unreadable('/tmp/zz/source /tmp/yy', exc, errors, 'TODO')
    collect._unreadable('/tmp/yy', exc, errors, 'TODO')  # different path that collides textually
    assert len(errors) == 2


def test_unreadable_dedupe_is_scoped_to_each_accumulator():
    exc = PermissionError(13, 'Permission denied')
    a, b = collect._ErrorList(), collect._ErrorList()
    collect._unreadable('/tmp/x', exc, a, 'TODO')
    assert len(a) == 1
    collect._unreadable('/tmp/x', exc, b, 'TODO')  # a later run must still report it
    assert len(b) == 1


def test_unreadable_messages_are_not_duplicated():
    errors = collect._ErrorList()
    exc = PermissionError(13, 'Permission denied')
    collect._unreadable('/tmp/x', exc, errors, 'git')
    collect._unreadable('/tmp/x', exc, errors, 'git')
    collect._unreadable('/tmp/x', exc, errors, 'TODO')  # same failure, other source
    assert len(errors) == 1
    collect._unreadable('/tmp/other', exc, errors, 'git')  # distinct failure kept
    assert len(errors) == 2


def test_icon_slug_matches_whole_tokens_only():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'folio'
        (base / 'public').mkdir(parents=True)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        (base / 'public' / 'portfolio-logo.png').write_bytes(b'x' * 50)
        found = collect.find_icon(base)
        assert found is not None and found.name == 'favicon.svg'


def test_find_icon_falls_back_when_named_logo_is_unreadable():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'acme-app'
        (base / 'public').mkdir(parents=True)
        (base / 'public' / 'favicon.svg').write_text('<svg/>')
        bad = base / 'public' / 'acme-app-logo.png'
        bad.write_bytes(b'x' * 50)
        bad.chmod(0)
        try:
            found = collect.find_icon(base)
            assert found is not None and found.name == 'favicon.svg'
        finally:
            bad.chmod(0o644)


def test_find_icon_missing_dir_returns_none():
    with tempfile.TemporaryDirectory() as d:
        assert collect.find_icon(Path(d) / 'nope') is None
        assert collect.load_icon(Path(d) / 'nope') is None


def test_paths_from_env_overrides():
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ)
        env.update({'AGENT_DASHBOARD_HERMES_HOME': d + '/h', 'AGENT_DASHBOARD_CODEX_HOME': d + '/c',
                    'AGENT_DASHBOARD_DOCS_DIR': d + '/docs', 'AGENT_DASHBOARD_CACHE_DIR': d + '/cache'})
        out = subprocess.check_output(
            [sys.executable, '-c',
             'import collect; print(collect.HERMES_HOME, collect.CODEX_HOME, collect.DOCS_DIR, collect.CACHE_DIR)'],
            cwd=Path(collect.__file__).parent, env=env, text=True)
        assert out.split() == [d + '/h', d + '/c', d + '/docs', d + '/cache']


def test_paths_default_when_env_unset():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('AGENT_DASHBOARD_')}
    env['HOME'] = '/tmp/fake-home'
    out = subprocess.check_output(
        [sys.executable, '-c',
         'import collect; print(collect.HERMES_HOME, collect.CODEX_HOME, collect.DOCS_DIR, collect.CACHE_DIR)'],
        cwd=Path(collect.__file__).parent, env=env, text=True)
    assert out.split() == ['/tmp/fake-home/.hermes', '/tmp/fake-home/.codex',
                           '/tmp/fake-home/Documents', '/tmp/fake-home/Library/Caches/agent-dashboard']


def test_scratch_root_env_override():
    with tempfile.TemporaryDirectory() as d:
        cache = Path(d) / 'cache'
        with patch.dict(os.environ, {'AGENT_DASHBOARD_CACHE_DIR': str(cache)}), \
                patch.multiple(collect, HERMES_HOME=Path(d) / 'h', CODEX_HOME=Path(d) / 'c'):
            root = collect._scratch_root()
            assert root.samefile(cache / 'scratch')
            assert root.stat().st_mode & 0o777 == 0o700


def test_scratch_root_resolves_dotdot_cache_without_creating_skipped_dirs():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        weird = str(base / 'skipped' / '..' / 'cache')
        with patch.dict(os.environ, {'AGENT_DASHBOARD_CACHE_DIR': weird}), \
                patch.multiple(collect, HERMES_HOME=Path('/nonexistent-h'), CODEX_HOME=Path('/nonexistent-c')):
            root = collect._scratch_root()
            assert root.samefile(base / 'cache' / 'scratch')
            assert not (base / 'skipped').exists()


def test_entrypoint_blocks_signal_races_around_child_launch():
    import importlib.util
    import signal

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)

    def run(mode):
        spawned = []

        class RaceProc:
            def __init__(self, cmd, *a, **kw):
                self.cmd = cmd
                self._rc = None
                spawned.append(self)
                joined = ' '.join(map(str, cmd))
                is_collect = 'collect.py' in joined and '--watch' not in joined
                is_server = 'http.server' in joined and 'collect.py' not in joined
                if mode == 'server' and is_collect:
                    self._rc = 0  # first collection succeeds immediately
                if (mode == 'first' and is_collect) or (mode == 'server' and is_server):
                    os.kill(os.getpid(), signal.SIGTERM)  # TERM lands inside Popen

            def poll(self):
                return self._rc

            @property
            def returncode(self):
                return self._rc

            def terminate(self):
                self._rc = -15

            def wait(self, timeout=None):
                if self._rc is None:
                    raise subprocess.TimeoutExpired(self.cmd, timeout)
                return self._rc

        try:
            with tempfile.TemporaryDirectory() as d:
                base = Path(d)
                env = {'OUT_DIR': str(base / 'out'), 'AGENT_DASHBOARD_CACHE_DIR': str(base / 'cache'),
                       'PORT': '1111', 'DAYS': '7', 'INTERVAL': '1'}
                with patch.dict(os.environ, env), patch.object(ep.subprocess, 'Popen', RaceProc):
                    rc = ep.main()
            return rc, [p.cmd for p in spawned], [p._rc for p in spawned]
        finally:
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)

    rc1, cmds1, _ = run('first')
    assert rc1 == 0 and len(cmds1) == 1 and 'http.server' not in ' '.join(map(str, cmds1[0]))
    rc2, cmds2, rcs2 = run('server')
    assert rc2 == 0 and len(cmds2) == 2 and 'http.server' in ' '.join(map(str, cmds2[1])) and rcs2[1] == -15


def test_entrypoint_shutdown_is_bounded_when_first_collector_hangs():
    import importlib.util
    import signal

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    procs = []

    class HungProc:
        def __init__(self, cmd, *a, **kw):
            self.cmd = cmd
            self._rc = None
            self.signalled = False
            self.killed = False
            procs.append(self)

        @property
        def returncode(self):
            return self._rc

        def poll(self):
            return self._rc

        def terminate(self):
            self.signalled = True  # unresponsive: stays alive after TERM

        def kill(self):
            self.killed = True
            self._rc = -9

        def wait(self, timeout=None):
            if self._rc is not None:
                return self._rc
            if not self.signalled:
                os.kill(os.getpid(), signal.SIGTERM)
            raise subprocess.TimeoutExpired(self.cmd, timeout)

    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    try:
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            env = {'OUT_DIR': str(base / 'out'), 'AGENT_DASHBOARD_CACHE_DIR': str(base / 'cache'),
                   'PORT': '1111', 'DAYS': '7', 'INTERVAL': '1'}
            with patch.dict(os.environ, env), patch.object(ep.subprocess, 'Popen', HungProc):
                rc = ep.main()
        assert rc == 0
        assert len(procs) == 1 and procs[0].signalled and procs[0].killed
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)


def test_server_bootstrap_needs_go_byte_and_dies_on_term_in_grace():
    import importlib.util

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)

    r = subprocess.run([sys.executable, '-c', ep.SERVER_BOOTSTRAP, '0', '.'],
                       input='', capture_output=True, text=True, timeout=5)
    assert r.returncode == 1  # no go byte -> never starts serving

    p = subprocess.Popen([sys.executable, '-c', ep.SERVER_BOOTSTRAP, '0', '.'],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.stdin.write(b'1')
    p.stdin.flush()
    p.terminate()  # TERM during the grace pause
    rc = p.wait(timeout=5)
    assert rc != 0


def test_entrypoint_unexpected_epipe_is_failure():
    import importlib.util

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)

    class Proc:
        def __init__(self, cmd, *a, **kw):
            joined = ' '.join(map(str, cmd))
            self._rc = 0 if ('collect.py' in joined and '--watch' not in joined) else None
            if kw.get('stdin') is not None:
                os.close(os.dup(kw['stdin']))  # child dies before reading the go byte

        @property
        def returncode(self):
            return self._rc

        def poll(self):
            return self._rc

        def terminate(self):
            self._rc = -15

        def kill(self):
            self._rc = -9

        def wait(self, timeout=None):
            return self._rc

    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        env = {'OUT_DIR': str(base / 'out'), 'AGENT_DASHBOARD_CACHE_DIR': str(base / 'cache'),
               'PORT': '1111', 'DAYS': '7', 'INTERVAL': '1'}
        with patch.dict(os.environ, env), patch.object(ep.subprocess, 'Popen', Proc):
            rc = ep.main()
    assert rc == 1


def test_entrypoint_child_process_gets_unblocked_signals():
    import importlib.util
    import signal

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    probe = ('import signal; '
             'print(bool(signal.pthread_sigmask(signal.SIG_BLOCK, set()) & {signal.SIGTERM, signal.SIGINT}))')
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
    try:
        out = subprocess.check_output([sys.executable, '-c', probe],
                                      preexec_fn=ep._reset_child_signals, text=True)
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM, signal.SIGINT})
    assert out.strip() == 'False'


def test_entrypoint_handles_term_during_first_collection_and_normalizes_cache():
    import importlib.util
    import signal

    spec = importlib.util.spec_from_file_location('entrypoint_mod', Path(collect.__file__).with_name('entrypoint.py'))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    spawned = []

    class FakeProc:
        def __init__(self, cmd, *a, **kw):
            self.cmd = cmd
            self.env = kw.get('env') or {}
            self._rc = None
            self.handler_installed = signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, None)
            spawned.append(self)

        def poll(self):
            return self._rc

        def terminate(self):
            self._rc = -15

        def wait(self, timeout=None):
            if self._rc is None:
                if '--watch' not in self.cmd and 'http.server' not in self.cmd:
                    os.kill(os.getpid(), signal.SIGTERM)  # TERM arrives during first collection
                raise subprocess.TimeoutExpired(self.cmd, timeout)
            return self._rc

    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    try:
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            out = base / 'out'
            cache_spelling = base / 'skipped' / '..' / 'cache'
            env = {'OUT_DIR': str(out), 'AGENT_DASHBOARD_CACHE_DIR': str(cache_spelling),
                   'PORT': '1111', 'DAYS': '7', 'INTERVAL': '1'}
            with patch.dict(os.environ, env), patch.object(ep.subprocess, 'Popen', FakeProc):
                rc = ep.main()
            assert rc == 0
            assert len(spawned) == 1 and 'http.server' not in spawned[0].cmd
            assert spawned[0].handler_installed
            assert spawned[0].env['AGENT_DASHBOARD_CACHE_DIR'] == str((base / 'cache').resolve())
            assert not (base / 'skipped').exists()
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)




def test_load_repo_url_ignores_git_dir_override_and_stub_git():
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        other = base / 'other'
        other.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=other, check=True)
        subprocess.run(['git', '-C', str(other), 'remote', 'add', 'origin',
                        'https://github.com/o/other.git'], check=True)
        plain = base / 'plain'
        plain.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=plain, check=True)
        with mock.patch.dict(os.environ, {'GIT_DIR': str(other / '.git')}):
            assert collect.load_repo_url(plain) is None
        # a stub .git/HEAD must not inherit the enclosing repo's URL
        outer = base / 'outer'
        outer.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=outer, check=True)
        subprocess.run(['git', '-C', str(outer), 'remote', 'add', 'origin',
                        'https://github.com/o/outer.git'], check=True)
        nested = outer / 'nested'
        (nested / '.git').mkdir(parents=True)
        (nested / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        assert collect.load_repo_url(nested) is None


def test_load_repo_url_tolerates_non_utf8_origin():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'proj'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        with open(repo / '.git' / 'config', 'ab') as fh:
            fh.write(b'[remote "origin"]\n\turl = https://github.com/o/\xffx.git\n')
        assert collect.load_repo_url(repo) is None


def test_github_url_rejects_dot_segments():
    assert collect.github_url('https://github.com/owner/..') is None
    assert collect.github_url('https://github.com/./repo') is None
    assert collect.github_url('https://github.com/owner/repo') == 'https://github.com/owner/repo'


def test_oversized_config_is_rejected_before_git_runs():
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'proj'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        (repo / '.git' / 'config').write_text(
            '[remote "origin"]\n\turl = https://github.com/o/r.git\n' + '#\n' * (260 * 1024))
        def boom(*a, **k):
            raise AssertionError('git must not run on an over-limit config')
        with mock.patch.object(collect, '_git', boom):
            assert collect.load_repo_url(repo) is None


def test_load_repo_url_trailing_space_project_dir():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'proj '
        repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin',
                        'https://github.com/o/r.git'], check=True)
        assert collect.load_repo_url(repo) == 'https://github.com/o/r'


def test_locate_config_preserves_commondir_trailing_space():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        store = base / 'store '
        store.mkdir()
        (store / 'config').write_text('[remote "origin"]\n\turl = https://github.com/o/r.git\n')
        (store / 'HEAD').write_text('ref: refs/heads/main\n')
        wd = base / 'gitdir'
        wd.mkdir()
        (wd / 'HEAD').write_text('ref: refs/heads/main\n')
        (wd / 'commondir').write_text(str(store) + '\n')
        proj = base / 'proj'
        proj.mkdir()
        (proj / '.git').write_text('gitdir: ../gitdir\n')
        assert collect._locate_config(proj) == store / 'config'
        (wd / 'commondir').write_text('../store /\n')
        assert collect._locate_config(proj).resolve() == (base / 'store ' / 'config').resolve()


def test_load_repo_url_uses_git_itself():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'proj'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        assert collect.load_repo_url(repo) is None
        subprocess.run(['git', 'remote', 'add', 'origin', 'git@github.com:me/proj.git'], cwd=repo, check=True)
        assert collect.load_repo_url(repo) == 'https://github.com/me/proj'
        subprocess.run(['git', 'remote', 'set-url', 'origin', 'https://gitlab.com/a/b.git'], cwd=repo, check=True)
        assert collect.load_repo_url(repo) is None


def test_load_repo_url_agrees_with_git_on_tricky_config():
    cases = [
        '# note \\\n[remote "origin"]\n\turl = https://github.com/o/r.git\n',
        '[remote "origin"] # c\n\turl = "https://github.com/o/right"-suffix.git\n',
        '[remote "upstream"]\n\tfetch = prefix\\\n[remote "origin"]\n\turl = https://github.com/u/up.git\n',
        '[remote "origin"]\n\turl = https://github.com/o/\\\n  right.git\n',
    ]
    with tempfile.TemporaryDirectory() as d:
        for i, cfg in enumerate(cases):
            gd = Path(d) / f'repo{i}' / '.git'
            (gd / 'objects').mkdir(parents=True)
            (gd / 'refs').mkdir()
            (gd / 'HEAD').write_text('ref: refs/heads/main\n')
            (gd / 'config').write_text(cfg)
            r = subprocess.run(['git', 'config', '--local', '--no-includes', '--get', 'remote.origin.url'],
                               cwd=gd.parent, capture_output=True, text=True)
            expected = collect.github_url(r.stdout.strip()) if r.returncode == 0 else None
            assert collect.load_repo_url(gd.parent) == expected, cfg


def test_load_repo_url_follows_worktrees():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / 'main'
        repo.mkdir()
        run = lambda *a, **k: subprocess.run(a, check=True, capture_output=True, **k)
        run('git', 'init', '-q', cwd=repo)
        run('git', '-C', str(repo), 'config', 'user.email', 'a@b.c')
        run('git', '-C', str(repo), 'config', 'user.name', 't')
        (repo / 'f.txt').write_text('x')
        run('git', '-C', str(repo), 'add', '.')
        run('git', '-C', str(repo), 'commit', '-qm', 'init')
        run('git', '-C', str(repo), 'remote', 'add', 'origin', 'https://github.com/o/r.git')
        wt = Path(d) / 'wt'
        run('git', '-C', str(repo), 'worktree', 'add', '-q', str(wt), '-b', 'x')
        assert collect.load_repo_url(wt) == 'https://github.com/o/r'


if __name__ == '__main__':
    suite = unittest.TestSuite(unittest.FunctionTestCase(f) for n, f in globals().items()
                               if n.startswith('test_') and callable(f))
    sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
