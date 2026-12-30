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


def _require_chrome_node():
    """Chrome/Node for the CDP tests; fail loudly instead of silently skipping."""
    chrome = (shutil.which('google-chrome') or shutil.which('chromium') or
              '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    missing = []
    if not Path(chrome).is_file():
        missing.append('Chrome')
    if shutil.which('node') is None:
        missing.append('Node.js')
    if missing:
        if os.environ.get('AD_REQUIRE_BROWSER_TESTS') == '1':
            raise AssertionError(
                'browser tests required (AD_REQUIRE_BROWSER_TESTS=1) but missing: '
                + ', '.join(missing))
        print('WARNING: skipping browser-level test - missing ' + ', '.join(missing)
              + '; set AD_REQUIRE_BROWSER_TESTS=1 to fail instead', file=sys.stderr)
        raise unittest.SkipTest('Chrome and Node required')
    return chrome


def _require_node():
    """Node.js for the pure-Node template tests; same gate as the CDP tests."""
    if shutil.which('node') is None:
        if os.environ.get('AD_REQUIRE_BROWSER_TESTS') == '1':
            raise AssertionError(
                'browser tests required (AD_REQUIRE_BROWSER_TESTS=1) but missing: Node.js')
        print('WARNING: skipping Node-backed template test - missing Node.js'
              '; set AD_REQUIRE_BROWSER_TESTS=1 to fail instead', file=sys.stderr)
        raise unittest.SkipTest('Node.js not found')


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
    _require_node()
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
    const window = {scrollY:0, scrollTo(){}, addEventListener(){}};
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
    assert 'ebtn tpin on' in g2 and 'data-action="unpin"' in g2 and '>Pinned<' in g2 and '>Alpha<' in g2
    assert g2.index('>Pinned<') < g2.index('>Alpha<')
    assert 'v pct' in det['alpha <zz>']
    assert 'class="ebtn"' in det['alpha <zz>'] and 'class="einput"' in det['alpha <zz>']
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
        cfg.write_text(json.dumps({'pin': ['b', 'a'], 'group': {'a': 'G'}}))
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


def test_serve_pin_group_validation():
    import importlib.util
    spec = importlib.util.spec_from_file_location('ad_serve', str(Path(__file__).resolve().parents[1] / 'serve.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg, err = mod.clean({'pin': ['a'], 'group': {'a': 'G', 'b': ''}})
    assert err is None and cfg == {'pin': ['a'], 'group': {'a': 'G'}}
    assert mod.clean({'evil': 1})[1]
    assert mod.clean({'pin': 'x'})[1]
    assert mod.clean({'group': {'a': 5}})[1]


def test_serve_field_actions_overflow_and_unreadable():
    import importlib.util
    spec = importlib.util.spec_from_file_location('ad_serve', str(Path(__file__).resolve().parents[1] / 'serve.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.clean({'pin': ['\ud800']})[1]
    assert mod.clean({'group': {'a': '\ud800'}})[1]
    # canonical size check counts an own '__proto__' group key like the browser does
    bigcfg = {'pin': [], 'group': {'__proto__': 'a' * 200}}
    i = 0
    while len(json.dumps(bigcfg, separators=(',', ':'), ensure_ascii=False).encode('utf-8')) <= mod.MAX_BYTES:
        bigcfg['group']['k%d' % i] = 'b' * 200
        i += 1
    assert mod.clean(bigcfg)[1] == 'config too large'
    del bigcfg['group']['k%d' % (i - 1)]
    assert mod.clean(bigcfg)[1] is None
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'overrides.json'
        data_dir = Path(d) / 'data'
        data_dir.mkdir()
        status = data_dir / 'status.json'
        status.write_text(json.dumps({'overrides_state': 'empty'}))
        assert mod.read_cfg(p) == ({'pin': [], 'group': {}}, 'missing')
        assert not mod.creation_allowed(None)
        assert mod.creation_allowed(str(data_dir))
        code, payload = mod.handle_action(p, {'action': 'pin', 'name': 'a'}, str(data_dir))
        assert code == 200 and payload == {'pin': ['a'], 'group': {}}
        code, payload = mod.handle_action(p, {'action': 'group', 'name': 'a', 'value': 'G'})
        assert code == 200 and payload == {'pin': ['a'], 'group': {'a': 'G'}}
        code, payload = mod.handle_action(p, {'action': 'unpin', 'name': 'a'})
        assert code == 200 and payload == {'pin': [], 'group': {'a': 'G'}}
        # at 500 pins a new pin is refused (400) and the existing pins are not evicted
        full = {'pin': ['p%d' % i for i in range(500)], 'group': {}}
        p.write_text(json.dumps(full))
        code, payload = mod.handle_action(p, {'action': 'pin', 'name': 'new'})
        assert code == 400 and 'limit' in payload['error']
        assert json.loads(p.read_text()) == full
        code, payload = mod.handle_action(p, {'action': 'pin', 'name': 'p0'})
        assert code == 200 and len(payload['pin']) == 500 and payload['pin'][-1] == 'p0'
        # an existing invalid file is never replaced by an edit
        p.write_text('{not json')
        assert mod.read_cfg(p) == (None, 'unreadable')
        code, payload = mod.handle_action(p, {'action': 'pin', 'name': 'z'})
        assert code == 500 and payload['error'] and p.read_text() == '{not json'
        p.write_text(json.dumps({'pin': ['a'], 'extra': 1}))
        assert mod.read_cfg(p) == (None, 'unreadable')
        code, payload = mod.handle_action(p, {'action': 'pin', 'name': 'z'})
        assert code == 500 and json.loads(p.read_text()) == {'pin': ['a'], 'extra': 1}
        # a raw file over 64 KiB is rejected even when it parses as valid JSON
        p.write_text(json.dumps({'pin': ['a']}) + ' ' * (mod.MAX_BYTES + 1))
        assert mod.read_cfg(p) == (None, 'unreadable')
        p.unlink()
        # a dangling symlink is not "missing": it is refused and never replaced
        link = Path(d) / 'link.json'
        link.symlink_to(Path(d) / 'nowhere.json')
        assert mod.read_cfg(link) == (None, 'unreadable')
        code, payload = mod.handle_action(link, {'action': 'pin', 'name': 'a'})
        assert code == 500 and os.path.islink(link)
        # legacy pin/group exists but could not be validated/seeded: refuse edits until a
        # publish establishes authoritative state; only a verified 'empty' allows creation
        cold = Path(d) / 'cfg2' / 'overrides.json'
        cold.parent.mkdir()
        status.write_text(json.dumps({'overrides_state': 'seed_failed'}))
        assert not mod.creation_allowed(str(data_dir))
        code, payload = mod.handle_action(cold, {'action': 'group', 'name': 'x', 'value': 'G'}, str(data_dir))
        assert code == 409 and not cold.exists()
        for state in ('ok', 'seeded', 'invalid', 'seed_failed', 'legacy_invalid', 'legacy_unmigrated', 'bogus'):
            status.write_text(json.dumps({'overrides_state': state}))
            assert not mod.creation_allowed(str(data_dir))
        status.unlink()
        assert not mod.creation_allowed(str(data_dir))   # missing signal is not permission
        status.write_text(json.dumps({'overrides_state': 'empty'}))
        assert mod.creation_allowed(str(data_dir))
        code, payload = mod.handle_action(cold, {'action': 'group', 'name': 'x', 'value': 'G'}, str(data_dir))
        assert code == 200 and payload == {'pin': [], 'group': {'x': 'G'}}
        # atomic no-replace creation: a second creator loses and leaves the first intact
        cp = Path(d) / 'create.json'
        assert mod.create_cfg(cp, {'pin': ['a'], 'group': {}})
        assert mod.create_cfg(cp, {'pin': ['b'], 'group': {}}) is False
        assert json.loads(cp.read_text()) == {'pin': ['a'], 'group': {}}
        # a concurrent seed winning the first-create race is merged, not overwritten
        cold2 = Path(d) / 'cfg3' / 'overrides.json'
        cold2.parent.mkdir()
        orig_create = mod.create_cfg
        calls = []
        def fake_create(path, cfg):
            calls.append(path)
            path.write_text(json.dumps({'pin': ['legacy'], 'group': {'legacy': 'G'}}))
            return False
        mod.create_cfg = fake_create
        try:
            code, payload = mod.handle_action(cold2, {'action': 'group', 'name': 'x', 'value': 'G'}, str(data_dir))
        finally:
            mod.create_cfg = orig_create
        assert len(calls) == 1
        assert code == 200 and payload == {'pin': ['legacy'], 'group': {'legacy': 'G', 'x': 'G'}}
        assert json.loads(cold2.read_text()) == payload
        # without hard-link support, creation is refused and no final path is exposed
        cold3 = Path(d) / 'cfg4' / 'overrides.json'
        cold3.parent.mkdir()
        orig_link = mod.os.link
        def no_link(*a, **k):
            raise OSError(1, 'Operation not permitted')
        mod.os.link = no_link
        try:
            assert mod.create_cfg(cold3, {'pin': ['a'], 'group': {}}) is False
            assert not cold3.exists()
            code, payload = mod.handle_action(cold3, {'action': 'pin', 'name': 'a'}, str(data_dir))
        finally:
            mod.os.link = orig_link
        assert code == 500 and not cold3.exists()
        assert list(cold3.parent.iterdir()) == []


def test_migrate_overrides_states_and_seed_failure():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        p = base / 'overrides.json'
        legacy = {'pin': ['a'], 'group': {'a': 'G'}}
        assert collect.migrate_overrides(legacy, p) == (['a'], {'a': 'G'}, 'seeded')
        assert json.loads(p.read_text()) == {'pin': ['a'], 'group': {'a': 'G'}}
        assert collect.migrate_overrides({'pin': ['b'], 'group': {}}, p) == (['a'], {'a': 'G'}, 'ok')
        assert collect.migrate_overrides({}, p) == (['a'], {'a': 'G'}, 'ok')
        # no legacy values and no sidecar: empty and editable, no file created
        q = base / 'empty.json'
        assert collect.migrate_overrides({}, q) == ([], {}, 'empty')
        assert not q.exists()
        # legacy that cannot pass validation is reported, not silently dropped
        bad = {'pin': ['a'], 'group': {'a': 'G', 'b': 'x' * 201}}
        r = base / 'bad.json'
        assert collect.migrate_overrides(bad, r) == (['a'], {'a': 'G', 'b': 'x' * 201}, 'seed_failed')
        assert not r.exists()
        # an existing invalid sidecar is reported invalid and left untouched
        s = base / 'invalid.json'
        s.write_text('{bad')
        assert collect.migrate_overrides(legacy, s) == (['a'], {'a': 'G'}, 'invalid')
        assert s.read_text() == '{bad'
        # dangling symlink sidecar is invalid, never "missing"
        link = base / 'dangling.json'
        link.symlink_to(base / 'nowhere.json')
        assert collect.read_overrides(link) == (None, 'invalid')
        assert collect.migrate_overrides(legacy, link)[2] == 'invalid'
        # raw sidecar over 64 KiB is invalid, matching the API
        big = base / 'big.json'
        big.write_text(json.dumps({'pin': ['a']}) + ' ' * (collect.PROJECTS_CFG_MAX_BYTES + 1))
        assert collect.read_overrides(big) == (None, 'invalid')
        # extra top-level keys are rejected by collector and API alike
        extra = base / 'extra.json'
        extra.write_text(json.dumps({'pin': ['a'], 'group': {}, 'hide': ['x']}))
        assert collect.read_overrides(extra) == (None, 'invalid')
        # projects.json state: absent is verified, malformed/dangling is unknown
        pc, st = collect.read_projects_cfg(base / 'nope.json')
        assert st == 'missing' and pc['pin'] == [] and pc['group'] == {}
        badp = base / 'projects-bad.json'
        badp.write_text('{bad')
        assert collect.read_projects_cfg(badp)[1] == 'invalid'
        plink = base / 'projects-link.json'
        plink.symlink_to(base / 'nope.json')
        assert collect.read_projects_cfg(plink)[1] == 'invalid'
        goodp = base / 'projects-ok.json'
        goodp.write_text(json.dumps({'pin': ['a'], 'group': {'a': 'G'}}))
        pc, st = collect.read_projects_cfg(goodp)
        assert st == 'ok' and pc['pin'] == ['a'] and pc['group'] == {'a': 'G'}
        assert collect.migrate_overrides({'pin': ['a'], 'group': {}}, base / 'any.json', legacy_state='invalid') == (['a'], {}, 'legacy_invalid')
        # baseline display is preserved alongside an invalid sibling that blocks migration
        longg = {'pin': ['alpha'], 'group': {'beta': 'B', 'long': 'x' * 201}}
        lp = base / 'projects-long.json'
        lp.write_text(json.dumps(longg))
        pcfg, pstate = collect.read_projects_cfg(lp)
        assert pstate == 'invalid'
        assert pcfg['pin'] == ['alpha'] and pcfg['group'] == {'beta': 'B', 'long': 'x' * 201}
        assert collect.migrate_overrides({'pin': pcfg['pin'], 'group': pcfg['group']},
                                         base / 'x.json', legacy_state=pstate) == (
            ['alpha'], {'beta': 'B', 'long': 'x' * 201}, 'legacy_invalid')
        # raw pin/group shapes are validated before normalization; bad shapes block
        for bad in ({'pin': 'a', 'group': {}}, {'pin': ['a', 3], 'group': {}},
                    {'pin': [], 'group': []}, {'pin': [], 'group': {'a': 5}},
                    {'pin': [''], 'group': {}}, {'pin': None}, {'group': None},
                    {'pin': [], 'group': {'a': 'x' * 201}}):
            bp = base / 'projects-shape.json'
            bp.write_text(json.dumps(bad))
            assert collect.read_projects_cfg(bp)[1] == 'invalid', bad
        # an invalid pin/group blocks certification without discarding unrelated settings
        mixed = base / 'projects-mixed.json'
        mixed.write_text(json.dumps({'pin': 'bad', 'hide': ['candidate'],
                                     'rename': {'a': 'Renamed'}, 'emoji': {'a': '🦄'}}))
        pcfg, pstate = collect.read_projects_cfg(mixed)
        assert pstate == 'invalid' and pcfg['hide'] == {'candidate'}
        assert pcfg['rename'] == {'a': 'Renamed'} and pcfg['emoji'] == {'a': '🦄'}
        assert collect.migrate_overrides({'pin': pcfg['pin'], 'group': pcfg['group']},
                                         base / 'x.json', legacy_state=pstate) == ([], {}, 'legacy_invalid')

        emptyok = base / 'projects-empty.json'
        emptyok.write_text(json.dumps({'pin': [], 'group': {}}))
        assert collect.read_projects_cfg(emptyok)[1] == 'ok'
        # nonempty legacy without a migration target is blocking, never "empty"
        env_backup = os.environ.pop('AGENT_DASHBOARD_OVERRIDES', None)
        try:
            assert collect.migrate_overrides({'pin': ['a'], 'group': {}}, None) == (['a'], {}, 'legacy_unmigrated')
        finally:
            if env_backup is not None:
                os.environ['AGENT_DASHBOARD_OVERRIDES'] = env_backup


def test_read_overrides_distinguishes_missing_and_invalid():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'overrides.json'
        assert collect.read_overrides(p) == (None, 'missing')
        p.write_text('{bad')
        assert collect.read_overrides(p) == (None, 'invalid')
        p.write_text(json.dumps({'pin': ['x' * 201], 'group': {}}))
        assert collect.read_overrides(p) == (None, 'invalid')
        p.write_text(json.dumps({'pin': ['b'], 'group': {'b': 'G'}}))
        assert collect.read_overrides(p) == ({'pin': ['b'], 'group': {'b': 'G'}}, 'ok')


def test_seed_overrides_validates_limits_and_protected_paths():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        p = base / 'cfg' / 'overrides.json'
        p.parent.mkdir()
        assert not collect.seed_overrides(p, {'pin': ['x' * 201], 'group': {}})
        assert not collect.seed_overrides(p, {'pin': ['p%d' % i for i in range(501)], 'group': {}})
        assert not collect.seed_overrides(p, {'pin': [], 'group': {'a': 'g' * 201}})
        assert not collect.seed_overrides(p, {'pin': [], 'group': {'k' * 201: 'v'}})
        assert not collect.seed_overrides(p, {'pin': [], 'group': {'a': 5}})
        assert not collect.seed_overrides(p, {'pin': [], 'group': {'k%d' % i: 'g' for i in range(501)}})
        assert not collect.seed_overrides(p, {'pin': [], 'group': {'k%d' % i: 'v' * 200 for i in range(500)}})
        assert not p.exists()
        for attr, sub in (('HERMES_HOME', 'hermes'), ('CODEX_HOME', 'codex'), ('DOCS_DIR', 'docs')):
            target = base / sub / 'overrides.json'
            target.parent.mkdir()
            with patch.object(collect, attr, base / sub):
                assert not collect.seed_overrides(target, {'pin': ['a'], 'group': {}})
            assert not target.exists()
        link = base / 'link.json'
        link.symlink_to(p)
        assert not collect.seed_overrides(link, {'pin': ['a'], 'group': {}})
        assert collect.seed_overrides(p, {'pin': ['a'], 'group': {'a': 'G', 'b': ''}})
        assert json.loads(p.read_text()) == {'pin': ['a'], 'group': {'a': 'G'}}
        p.write_text('keep me')
        assert not collect.seed_overrides(p, {'pin': ['b'], 'group': {}})
        assert p.read_text() == 'keep me'


def test_template_pin_hit_testing():
    css = TEMPLATE.read_text(encoding='utf-8')
    # the tile pin control is a real button layered over the tile, not a decorative span
    tpin = css.split('.tpin{', 1)[1].split('}', 1)[0]
    assert 'position:absolute' in tpin and 'z-index:2' in tpin
    assert '.tpin.on{' in css and '.tile .pin{' not in css
    assert '.ghead.stale{visibility:hidden}' in css


def test_template_native_hold_during_refusal():
    chrome = _require_chrome_node()
    groups = {'alpha': 'Work', 'literal': 'Pinned', 'control': 'Work\rTeam'}
    projects = [dict(name=name, path='/projects/' + name, running=int(name in groups),
                     pin=None if name in groups else 0, group=groups.get(name, ''),
                     hermes=[], codex=[], todo=dict(open=0, done=0, total=0, pct=None, items=[]),
                     hermes_total=0, codex_total=0)
                for name in [*groups, 'excluded']]
    data = dict(projects=projects, errors=[], window_days=7, generated_at='2026-01-02T03:04:05Z',
                totals=dict(projects=4, running=3, hermes_sessions=0, codex_sessions=0,
                            todo_done=0, todo_total=0))
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    # Chrome's private CDP pipe uses NUL-delimited JSON; no debug port or driver.
    js = r'''
    const assert = require('node:assert/strict'), html = require('node:fs').readFileSync(0);
    let reads = 0;
    const server = require('node:http').createServer((req, res) => {
      res.setHeader('Connection', 'close');
      if (req.url === '/') return res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}).end(html);
      if (req.url !== '/api/overrides') return res.writeHead(404).end();
      if (++reads > 1) return res.writeHead(500).end();
      res.end(process.argv[3]);
    });
    server.listen(0, '127.0.0.1', async () => {
      const chrome = require('node:child_process').spawn(process.argv[1], [
        '--headless', '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
        '--user-data-dir=' + process.argv[2], '--remote-debugging-pipe', '--window-size=1200,900',
        'about:blank'], {stdio:['ignore','ignore','ignore','pipe','pipe']});
      const timer = setTimeout(() => {
        console.error('CDP timeout', id, reads);
        process.exitCode = 1;
        chrome.kill();
        server.close();
      }, 10000);
      let id = 0, buffer = '', sessionId;
      const pending = new Map();
      chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
        const messages = (buffer + chunk).split('\0');
        buffer = messages.pop();
        for (const msg of messages){
          const m = JSON.parse(msg);
          if (m.method === 'Runtime.exceptionThrown') console.error(m.params.exceptionDetails.exception?.description);
          if (m.id) { pending.get(m.id)(m); pending.delete(m.id); }
        }
      });
      async function call(method, params = {}){
        const reply = new Promise(resolve => pending.set(++id, resolve));
        chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
        const m = await reply;
        assert.ifError(m.error);
        return m.result;
      }
      async function evaluate(expression){
        const r = await call('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true});
        assert.ifError(r.exceptionDetails);
        return r.result.value;
      }
      try {
        const tabs = async () => (await call('Target.getTargets')).targetInfos.filter(t => t.type === 'page');
        const pages = await tabs();
        assert.equal(pages.length, 1);
        sessionId = (await call('Target.attachToTarget', {targetId:pages[0].targetId, flatten:true})).sessionId;
        await call('Runtime.enable');
        await call('Page.navigate', {url:'http://127.0.0.1:' + server.address().port + '/'});
        while (!await evaluate('typeof resyncBusy !== "undefined" && !resyncBusy'))
          await new Promise(resolve => setTimeout(resolve, 20));
        assert.equal(await evaluate('canEdit()'), true);
        const point = await evaluate(`(() => {
          listFilter.value = 'running'; listFilter.dispatchEvent(new Event('change'));
          window.held = grid.querySelector('.tile[data-key="/projects/control"]');
          held.scrollIntoView({block:'center'});
          held.onclick = e => window.clicked = e.isTrusted;
          window.layout = () => JSON.stringify([...grid.children].map(n => n.getBoundingClientRect()));
          window.before = layout();
          window.labels = () => [...grid.querySelectorAll('.ghead')].map(h =>
            [h.dataset.kind, h.textContent, getComputedStyle(h).visibility]);
          const r = held.getBoundingClientRect();
          return {x:r.x+r.width/2, y:r.y+r.height/2};
        })()`);
        const mouse = type => call('Input.dispatchMouseEvent', {...point,type,button:'left',clickCount:1});
        await mouse('mousePressed');
        await evaluate('resyncEdit()');
        assert.equal(reads, 2);
        assert.equal(await evaluate('pointerDown && !canEdit() && held.isConnected && layout() === before'), true);
        const visible = [['group','Pinned','visible'], ['group','Work\nTeam','visible']];
        assert.deepEqual(await evaluate('labels()'), [['pinned','Pinned','hidden'], ...visible]);
        await mouse('mouseReleased');
        assert.equal(await evaluate('window.clicked && !held.isConnected && expanded === "/projects/control"'), true);
        assert.deepEqual(await evaluate('labels()'), [visible[0], ['group','Work','visible'], visible[1]]);
        sessionId = undefined;
        assert.deepEqual((await tabs()).map(t => t.targetId), [pages[0].targetId]);
      } catch (e) { console.error(e); process.exitCode = 1; }
      finally {
        clearTimeout(timer);
        server.close();
        chrome.kill();
      }
    });'''
    with tempfile.TemporaryDirectory(prefix='dashboard-hold-') as profile:
        subprocess.run(['node', '-e', js, chrome, profile, json.dumps(dict(pin=['alpha'], group=groups))],
                       input=html, text=True, check=True, timeout=15)


def _editor_node_fixture():
    _require_node()
    todo = {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
            'first_open': None, 'items_truncated': False, 'items': []}
    data = {
        'generated_at': '2026-01-02T03:04:05+00:00',
        'window_days': 7,
        'errors': [],
        'totals': {'projects': 2, 'hermes_sessions': 0, 'codex_sessions': 0,
                   'running': 0, 'todo_done': 0, 'todo_total': 0},
        'projects': [
            {'name': 'alpha', 'path': '/tmp/alpha', 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0, 'todo': dict(todo), 'hermes': [], 'codex': []},
            {'name': 'scratchy', 'path': '/private/tmp/scratchy', 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0, 'todo': dict(todo), 'hermes': [], 'codex': []},
        ],
    }
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    script = html.split('<script>')[1].split('</script>')[0]
    js = '''const nodes = {'status-data':{textContent:process.argv[1]}};
    function el(id){
      const e = {id, textContent:'', innerHTML:'', hidden:false, scrollTop:0, __l:{},
        querySelectorAll(){return [];}, querySelector(){return null;}, contains(){return false;},
        classList:{add(){},remove(){},toggle(){},contains(){return false;}}};
      e.addEventListener = (t,f) => { (e.__l[t] ??= []).push(f); };
      return e;
    }
    const docL = {}, winL = {};
    const document = {getElementById:id => nodes[id] ??= el(id),
      addEventListener(t,f){ (docL[t] ??= []).push(f); }, activeElement: null};
    document.getElementById('listFilter').value = 'all';
    document.getElementById('sort').value = 'recent';
    const window = {scrollY:0, scrollTo(){}, addEventListener(t,f){ (winL[t] ??= []).push(f); }};
    const location = {pathname:'/'};
    let pollTick;
    const setInterval = (fn, ms) => { if (ms === 15000) pollTick = fn; return 0; };
    let fetchImpl = () => Promise.reject(new Error('no network'));
    const fetch = (...args) => fetchImpl(...args);''' + script
    return data, js


def _check_numeric_group(refresh):
    data, js = _editor_node_fixture()
    data['projects'][1].update(name='beta', path='/tmp/beta')
    initial = json.dumps(data) if refresh else None
    data['projects'][1]['group'] = 7
    if refresh:
        data['generated_at'] = '2026-01-02T03:04:06+00:00'
        js += '\nrequire("assert")(applyStatus(JSON.parse(process.argv[2])));'
    js += '''
    const check = require('assert');
    check.strictEqual(nodes.count.textContent, '2 of 2 projects');
    for (const key of ['/tmp/alpha', '/tmp/beta']) check(grid.innerHTML.includes(`data-key="${key}"`));
    check(!grid.innerHTML.includes('class="ghead"'));
    const tile = {dataset:{key:'/tmp/alpha'}, closest(sel){return sel === '.tile' ? this : null;}};
    grid.__l.click.forEach(fn => fn({target:tile}));
    check(grid.innerHTML.includes('class="einput" data-name="alpha"'));
    const input = {dataset:{name:'beta'}, value:'draft'};
    const head = {dataset:{kind:'group', group:'7'}, classList:new Set()};
    grid.querySelectorAll = sel => sel === '.ghead' ? [head] : sel === '.einput' ? [input] : [];
    lockEditorToPublished();
    check(input.disabled && input.value === '' && head.classList.has('stale'));
    '''
    snapshot = json.dumps(data)
    subprocess.run(['node', '-e', js, initial or snapshot, snapshot], check=True)


def test_numeric_group_cold_load():
    _check_numeric_group(False)


def test_numeric_group_refresh():
    _check_numeric_group(True)


def test_template_editor_projection_deferral_and_seq():
    data, js = _editor_node_fixture()
    js += '''
    (async () => {
      const D = JSON.parse(process.argv[1]);
      const tick = () => new Promise(r => setTimeout(r, 5));
      const resp = cfg => ({ok: true, status: 200, json: async () => cfg});
      const out = {};
      apiReady = true;
      editCfg = {pin: ['scratchy'], group: {'scratchy': 'Grp', 'alpha': 'A'}};
      const m = buildProjects(D);
      out.scratchInProjects = m.projects.some(p => p.name === 'scratchy' && p.pin === 0);
      out.scratchFolded = m.scratchProjects.length;
      out.alphaGroup = (m.projects.find(p => p.name === 'alpha') || {}).group;
      apiReady = false;
      out.staticReadOnly = detailHtml(m.projects.find(p => p.name === 'alpha')).includes('disabled');
      apiReady = true;
      out.editableWhenReady = !detailHtml(m.projects.find(p => p.name === 'alpha')).includes('disabled');
      render();
      const grid1 = nodes.grid.innerHTML;
      out.renderPinned = grid1.includes('>Pinned<') && grid1.includes('data-key=\"/private/tmp/scratchy\"') && !grid1.includes('__scratch__');
      out.gridGroup = grid1.includes('>A<');
      const dAlpha = detailHtml(m.projects.find(p => p.name === 'alpha'));
      const dScr = detailHtml(m.projects.find(p => p.name === 'scratchy'));
      out.btnAction = dAlpha.includes('data-action=\"pin\"') && dScr.includes('data-action=\"unpin\"');
      editCfg = {pin: [], group: {}};
      render();
      const grid2 = nodes.grid.innerHTML;
      out.unpinRender = !grid2.includes('>Pinned<') && !grid2.includes('data-key=\"/private/tmp/scratchy\"') && grid2.includes('data-key=\"__scratch__\"');
      // saves are serialized in user-action order; the next POST waits for the previous response
      const calls = [];
      fetchImpl = (url, opts) => new Promise((res, rej) => calls.push({url, opts, res, rej}));
      saveEdit('pin', 'alpha');
      saveEdit('group', 'alpha', 'B');
      await tick();
      out.firstOnly = calls.length === 1 && JSON.parse(calls[0].opts.body).action === 'pin';
      calls[0].res(resp({pin: ['alpha'], group: {}}));
      await tick();
      out.secondIssued = calls.length === 2 && JSON.parse(calls[1].opts.body).action === 'group';
      out.afterFirst = JSON.parse(JSON.stringify(editCfg));
      calls[1].res(resp({pin: ['alpha'], group: {'alpha': 'B'}}));
      await tick();
      out.afterBoth = JSON.parse(JSON.stringify(editCfg));
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return Promise.resolve({ok: false, status: 500, json: async () => ({error: 'boom'})});
        return Promise.resolve(resp(JSON.parse(JSON.stringify(editCfg))));
      };
      saveEdit('pin', 'zzz');
      await tick();
      out.failKeeps = JSON.stringify(editCfg) === JSON.stringify(out.afterBoth);
      // a button carries its action from render time, not from mutable config
      const posts = [];
      fetchImpl = (url, opts) => { posts.push(JSON.parse(opts.body)); return Promise.resolve(resp(editCfg)); };
      editCfg = {pin: [], group: {}};
      const staleBtn = {dataset: {name: 'alpha', action: 'unpin'}, closest: sel => sel === '.ebtn' ? staleBtn : null};
      nodes.grid.__l.click[0]({target: staleBtn, stopPropagation(){}, preventDefault(){}});
      await tick();
      out.boundAction = posts.length === 1 && posts[0].action === 'unpin' && posts[0].name === 'alpha';
      // redraws are deferred while an editor input holds focus, then flushed on focusout
      fetchImpl = () => Promise.reject(new Error('no network'));
      const beforeF = nodes.grid.innerHTML;
      document.activeElement = {tagName: 'INPUT'};
      nodes.grid.contains = () => true;
      editCfg = {pin: ['alpha'], group: {}};
      render();
      out.focusRenderHeld = nodes.grid.innerHTML === beforeF && deferredRender;
      document.activeElement = null;
      docL.focusout[0]();
      out.focusFlushed = nodes.grid.innerHTML !== beforeF;
      // pointer press holds poll/render redraws until pointerup
      const before = nodes.grid.innerHTML;
      winL.pointerdown[0]();
      editCfg = {pin: ['alpha'], group: {'alpha': 'A'}};
      render();
      out.deferredRenderHeld = nodes.grid.innerHTML === before;
      const D2 = JSON.parse(JSON.stringify(D));
      D2.generated_at = '2026-01-02T04:05:06+00:00';
      D2.projects.push(Object.assign({}, D.projects[0], {name: 'beta', path: '/tmp/beta'}));
      applyStatus(D2);
      docL.focusout[0]();
      out.deferredPollHeld = nodes.grid.innerHTML === before;
      winL.pointerup[0]();
      await tick();
      const after = nodes.grid.innerHTML;
      // alpha is the only grouped project and it is pinned; a pinned-only grouped
      // project must not synthesize a Pinned section (see the dedicated test).
      out.flushed = after !== before && after.includes('data-key="/tmp/beta"');
      // a POST that lost its response is reconciled from an authoritative GET
      const rec = [];
      fetchImpl = (url, opts) => new Promise((res, rej) => rec.push({opts, res, rej}));
      saveEdit('pin', 'alpha');
      await tick();
      out.reconcilePosted = rec.length === 1 && rec[0].opts.method === 'POST';
      rec[0].rej(new Error('network'));
      await tick();
      out.reconcileGet = rec.length === 2 && !rec[1].opts.method;
      rec[1].res(resp({pin: ['alpha'], group: {}}));
      await tick();
      out.reconcileApplied = editCfg.pin.length === 1 && editCfg.pin[0] === 'alpha';
      // reconciliation is fenced against a newer queued action
      const rec2 = [];
      fetchImpl = (url, opts) => new Promise((res, rej) => rec2.push({opts, res, rej}));
      saveEdit('pin', 'beta');
      await tick();
      rec2[0].rej(new Error('lost'));
      await tick();
      saveEdit('unpin', 'alpha');
      rec2[1].res(resp({pin: ['STALE'], group: {}}));
      await tick();
      out.reconcileFenced = editCfg.pin.length === 1 && editCfg.pin[0] === 'alpha'
        && rec2.length === 3 && JSON.parse(rec2[2].opts.body).action === 'unpin';
      rec2[2].res(resp({pin: [], group: {}}));
      await tick();
      out.queuedAfterReconcile = editCfg.pin.length === 0;
      // an unchanged poll must not swallow a deferred save redraw
      fetchImpl = () => Promise.reject(new Error('no network'));
      document.activeElement = {tagName: 'INPUT'};
      nodes.grid.contains = () => true;
      applyStatus(JSON.parse(JSON.stringify(S)));
      editCfg = {pin: ['alpha'], group: {'beta': 'ZZ'}};
      render();
      const beforeU = nodes.grid.innerHTML;
      out.unchangedHeld = nodes.grid.innerHTML === beforeU;
      document.activeElement = null;
      docL.focusout[0]();
      out.unchangedFlushPainted = nodes.grid.innerHTML !== beforeU && nodes.grid.innerHTML.includes('>ZZ<');
      // Escape discards a focused draft, suppresses its change save, and closes the detail
      let escPosts = 0;
      fetchImpl = (url, opts) => { if (opts && opts.method === 'POST') escPosts++; return Promise.reject(new Error('no network')); };
      expanded = '/tmp/alpha';
      editCfg = {pin: [], group: {}};
      const escInp = {tagName: 'INPUT', dataset: {name: 'alpha'}, value: 'DRAFT',
        classList: {contains: c => c === 'einput'},
        closest: sel => sel === '.einput' ? escInp : null,
        blur(){ escInp.blurred = true; document.activeElement = null; docL.focusout[0](); }};
      document.activeElement = escInp;
      nodes.grid.contains = x => x === escInp;
      docL.keydown[0]({key: 'Escape'});
      await tick();
      out.escapeClosed = expanded === null && escInp.blurred === true && escInp.value === '';
      out.escapeNoSave = escPosts === 0;
      // exhausted reconciliation marks the state unconfirmed, disables edits, guards handlers,
      // and a later poll recovers from the authoritative API
      let recFails = 0;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return Promise.reject(new Error('lost'));
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        recFails++;
        if (recFails <= 2) return Promise.resolve({ok: false, status: 503, json: async () => ({})});
        return Promise.resolve(resp({pin: ['alpha'], group: {'alpha': 'REC'}}));
      };
      editCfg = {pin: [], group: {}};
      saveEdit('pin', 'alpha');
      await new Promise(r => setTimeout(r, 400));
      out.unconfirmed = editUnconfirmed === true && canEdit() === false;
      out.disabledWhenUnconfirmed = detailHtml(m.projects.find(p => p.name === 'alpha')).includes('disabled');
      const guardFetch = fetchImpl;
      let guardPosts = 0;
      fetchImpl = (url, opts) => { if (opts && opts.method === 'POST') guardPosts++; return Promise.reject(new Error('no net')); };
      const gbtn = {dataset: {name: 'alpha', action: 'pin'}, closest: sel => sel === '.ebtn' ? gbtn : null};
      nodes.grid.__l.click[0]({target: gbtn, stopPropagation(){}, preventDefault(){}});
      const gsave = {dataset: {name: 'alpha', action: 'group'}, closest: sel => sel === '.ebtn' ? gsave : null};
      nodes.grid.__l.click[0]({target: gsave, stopPropagation(){}, preventDefault(){}});
      const ginp = {dataset: {name: 'alpha'}, value: 'X', closest: sel => sel === '.einput' ? ginp : null};
      nodes.grid.__l.click[0]({target: gsave, stopPropagation(){}, preventDefault(){}});
      await tick();
      out.guarded = guardPosts === 0;
      fetchImpl = guardFetch;
      await poll();
      out.recovered = editUnconfirmed === false && canEdit() === true && editCfg.group.alpha === 'REC';
      expanded = '/tmp/alpha';
      render();
      const published = {...D2, generated_at: '2026-01-02T04:30:00+00:00', overrides: {},
        projects: D2.projects.map(p => ({...p, pin: null, group: ''}))};
      const refused = {ok: false, status: 500};
      out.authorityLost = [];
      out.authorityBack = [];
      for (const fail of [async () => refused, async () => resp({pin: []}),
                          async () => ({ok: true, json: async () => JSON.parse('{')}),
                          async () => { throw new Error('offline'); }]) {
        const cached = nodes.grid.innerHTML.includes('value="REC"');
        fetchImpl = url => url === 'status.json' ? Promise.resolve(resp(published)) : fail();
        await poll();
        out.authorityLost.push(cached && S.generated_at === published.generated_at
          && !apiReady && !editStateReady() && !canEdit() && !nodes.grid.innerHTML.includes('REC')
          && nodes.grid.innerHTML.includes('data-action="pin" disabled')
          && nodes.grid.innerHTML.includes('value="" disabled'));
        fetchImpl = guardFetch;
        await poll();
        out.authorityBack.push(apiReady && editStateReady() && canEdit()
          && nodes.grid.innerHTML.includes('value="REC">')
          && nodes.grid.innerHTML.includes('data-action="unpin">'));
      }
      {
        const input = {tagName: 'INPUT', dataset: {name: 'alpha'}, value: 'DRAFT'};
        const button = {dataset: {name: 'alpha', action: 'unpin'}, textContent: 'Unpin'};
        const tile = {dataset: {key: '/tmp/alpha'}, pinned: true,
          closest(sel){ return sel === '.tile' ? this : null; },
          classList: {toggle(c, on){ if (c === 'has-pin') tile.pinned = on; }},
          querySelector(sel){ return sel === '.pin' ? this.marker : null; }};
        const {contains, querySelectorAll} = grid;
        grid.contains = x => x === input;
        const heads = [];
        grid.querySelectorAll = sel => ({'.ghead': heads, '.einput': [input], '.ebtn': [button], '.tile[data-key]': [tile]}[sel] || []);
        let gets = 0, posts = 0, result = resp({pin: [], group: {alpha: 'Fresh'}});
        fetchImpl = async (url, opts) => {
          if (opts.method === 'POST') { posts++; return refused; }
          if (url === 'api/overrides') { gets++; return result; }
          return resp(published);
        };
        document.activeElement = input;
        await pollTick();
        const held = gets === 1 && canEdit() && editCfg.group.alpha === 'REC' && input.value === 'DRAFT';
        document.activeElement = null;
        docL.focusout[0]();
        await pollTick();
        out.focusFresh = held && editCfg.group.alpha === 'Fresh' && grid.innerHTML.includes('value="Fresh"');
        result = resp({pin: ['alpha'], group: {alpha: 'REC'}});
        await pollTick();
        document.activeElement = input;
        result = refused;
        const prior = gets;
        await pollTick();
        await tick();
        out.focusLost = gets === prior + 1 && !posts && !apiReady && !canEdit()
          && input.disabled && input.value === '' && button.disabled;
        document.activeElement = null;
        docL.focusout[0]();
        fetchImpl = guardFetch;
        await poll();
        Object.assign(input, {disabled: false, value: 'REC'});
        button.disabled = false; button.textContent = 'Unpin'; button.dataset.action = 'unpin';
        tile.pinned = true;
        const beforePress = grid.innerHTML;
        function mountHeads(html){
          heads.length = 0;
          // HTML input preprocessing happens before attributes are tokenized.
          html = html.replace(/\\r\\n?/g, '\\n');
          for (const [, kind, group, sid, textContent] of html.matchAll(/data-kind="([^"]+)" data-group="([^"]+)" data-sid="([^"]+)" data-depth="\\d+" aria-expanded="(?:true|false)"[^>]*>([^<]+)</g))
            heads.push({dataset: {kind, group, sid}, textContent, classList: new Set()});
        }
        mountHeads(beforePress);
        let deliver;
        fetchImpl = () => new Promise(resolve => { deliver = resolve; });
        const reading = resyncEdit();
        winL.pointerdown[0]();
        deliver(refused);
        await reading;
        out.pressLost = grid.innerHTML === beforePress && !tile.pinned
          && button.disabled && button.textContent === 'Pin' && button.dataset.action === 'pin'
          && input.disabled && input.value === '' && !canEdit();
        // alpha is the only grouped project and it is pinned, so a pinned-only grouped
        // grid must not synthesize a Pinned (or Ungrouped) heading; stale-heading
        // coverage for a real Pinned section lives in pressSections below.
        out.pressHeads = !heads.some(h => h.textContent === 'Pinned')
          && !heads.some(h => h.textContent === 'Ungrouped');
        winL.pointerup[0]();
        await tick();
        out.pressFlush = grid.innerHTML !== beforePress && !grid.innerHTML.includes('class="ghead"')
          && grid.innerHTML.includes('data-action="pin" disabled');
        // Repeat with a click dispatched before the release timer runs.
        fetchImpl = guardFetch;
        await poll();
        tile.pinned = true;
        fetchImpl = () => new Promise(resolve => { deliver = resolve; });
        const repeat = resyncEdit();
        winL.pointerdown[0]();
        deliver(refused);
        await repeat;
        const mounted = grid.innerHTML === beforePress && !tile.pinned && expanded === tile.dataset.key;
        winL.pointerup[0]();
        grid.__l.click.forEach(fn => fn({target: tile}));
        await tick();
        out.pressClick = mounted && expanded === null && !grid.innerHTML.includes('class="ghead"');
        const oldFilter = listFilter.value, oldS = S;
        const alpha = published.projects.find(p => p.name === 'alpha');
        out.pressSections = [];
        for (const filtered of [true, false]){
          listFilter.value = filtered ? 'running' : 'all';
          S = {...published, projects: [{...alpha, running: 1, group: 'Work'},
            {...alpha, name: 'other', path: '/tmp/other', running: 0,
              pin: filtered ? 0 : null, group: filtered ? '' : 'Pinned'}]};
          applyEdit({pin: ['alpha'], group: {alpha: 'Work', other: 'Pinned'}}, null);
          const heldHtml = grid.innerHTML;
          mountHeads(heldHtml);
          const read = resyncEdit();
          winL.pointerdown[0]();
          deliver(refused);
          await read;
          const hidden = grid.innerHTML === heldHtml
            && (filtered
              // all grouped projects are pinned and the rest is ungrouped: no Pinned section
              ? heads.length === 0
              : heads.length === 2 && heads[0].dataset.kind === 'pinned'
                && heads[0].classList.has('stale')
                && heads.every(h => h.textContent === 'Pinned' && h.dataset.group === 'Pinned')
                && heads[1].dataset.kind === 'group' && !heads[1].classList.has('stale'));
          winL.pointerup[0]();
          await tick();
          mountHeads(grid.innerHTML);
          out.pressSections.push([hidden, heads.every(h => h.dataset.kind === 'group' && h.dataset.group === h.textContent)
            && heads.map(h => h.textContent).join(',') === (filtered ? 'Work' : 'Pinned,Work')]);
        }
        out.lineHeads = [];
        for (const group of ['Work\\rTeam', 'Work\\nTeam']){
          const other = group.includes('\\r') ? 'Work\\nTeam' : 'Work\\rTeam';
          S = {...published, projects: [{...alpha, group}]};
          mountHeads(buildGrid(buildProjects(S)).html);
          const kept = heads[0];
          mountHeads(buildGrid(buildProjects({...S, projects: [{...alpha, group: other}]})).html);
          const stale = heads[0];
          heads.push(kept);
          lockEditorToPublished();
          out.lineHeads.push(heads.every(h => h.dataset.group === 'Work\\nTeam'
              && h.dataset.sid && /^[!-~]+$/.test(h.dataset.sid))
            && kept.dataset.sid !== stale.dataset.sid && !kept.classList.has('stale') && stale.classList.has('stale'));
        }
        S = oldS; listFilter.value = oldFilter;
        expanded = tile.dataset.key;
        Object.assign(grid, {contains, querySelectorAll});
        fetchImpl = guardFetch;
        await poll();
      }
      let finishRead, finishPost;
      fetchImpl = (url, opts) => new Promise(resolve => {
        if (opts.method === 'POST') finishPost = resolve; else finishRead = resolve;
      });
      const staleRead = resyncEdit();
      saveEdit('group', 'alpha', 'Latest');
      finishRead(refused);
      await staleRead;
      out.failedReadFenced = savesInFlight === 1 && canEdit();
      finishPost(resp({pin: ['alpha'], group: {alpha: 'Latest'}}));
      await saveChain;
      out.latestSaved = canEdit() && nodes.grid.innerHTML.includes('value="Latest">');
      expanded = null;
      // concurrent recovery reads are serialized: a second resync is skipped while one runs
      editUnconfirmed = true; editPainted = false;
      const rq = [];
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        return new Promise(res => rq.push(res));
      };
      const rp1 = resyncEdit();
      const rp2 = resyncEdit();
      out.resyncSingle = rq.length === 1;
      rq[0](resp({pin: ['x'], group: {}}));
      await tick();
      await Promise.all([rp1, rp2]);
      out.resyncApplied = editCfg.pin[0] === 'x' && editUnconfirmed === false;
      // only a complete, valid pin/group payload is adopted
      out.invalidCfg = validEditCfg({pin: ['a']}) === false
        && validEditCfg({pin: ['a'], group: {}, z: 1}) === false
        && validEditCfg({pin: ['a'], group: {'a': 5}}) === false
        && validEditCfg({pin: ['a'], group: {}}) === true;
      apiReady = false; editPainted = false; editUnconfirmed = false;
      fetchImpl = (url, opts) => Promise.resolve(resp({pin: ['a']}));
      await loadEditCfg();
      out.partialIgnored = apiReady === false && canEdit() === false;
      // handlers only admit actions after the validated state has been painted
      apiReady = true; editUnconfirmed = false; editPainted = false;
      let paintPosts = 0;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') paintPosts++;
        return Promise.reject(new Error('no'));
      };
      const pbtn = {dataset: {name: 'alpha', action: 'pin'}, closest: sel => sel === '.ebtn' ? pbtn : null};
      document.activeElement = null;
      nodes.grid.__l.click[0]({target: pbtn, stopPropagation(){}, preventDefault(){}});
      await tick();
      out.guardUntilPainted = paintPosts === 0;
      render();
      out.paintedAllows = canEdit() === true;
      // an initial 409 is retried on later polls without enabling controls in between
      apiReady = false; editPainted = false; editUnconfirmed = false;
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        return Promise.resolve({ok: false, status: 409, json: async () => ({})});
      };
      await loadEditCfg();
      out.initial409 = apiReady === false && canEdit() === false;
      let hydrateTries = 0;
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        hydrateTries++;
        return Promise.resolve(resp({pin: ['alpha'], group: {'alpha': 'H'}}));
      };
      await poll();
      out.hydrateRetried = hydrateTries === 1 && apiReady === true && editCfg.group.alpha === 'H' && canEdit() === true;
      // while unconfirmed the disabled field mirrors the published projection
      editUnconfirmed = true; editPainted = false;
      editCfg = {pin: ['alpha'], group: {'alpha': 'STALE'}};
      const pubP = Object.assign({}, m.projects.find(p => p.name === 'alpha'), {group: 'PUB'});
      const dUnc = detailHtml(pubP);
      out.publishedField = dUnc.includes('disabled') && dUnc.includes('value=\"PUB\"') && !dUnc.includes('STALE');
      editUnconfirmed = false;
      // startup hydration shares the fenced single-flight read admission with recovery
      apiReady = false; editPainted = false; editUnconfirmed = false;
      const lf = [];
      fetchImpl = (url, opts) => new Promise(res => lf.push(res));
      const lf1 = resyncEdit();
      await tick();
      const lf2 = loadEditCfg();
      await tick();
      out.readFence = lf.length === 1;
      lf[0](resp({pin: ['q'], group: {}}));
      await tick();
      await Promise.all([lf1, lf2]);
      out.readFenceApplied = apiReady === true && editCfg.pin[0] === 'q';
      // a malformed 200 during reconciliation is a failed attempt, leading to unconfirmed
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {}};
      let badGET = 0;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return Promise.reject(new Error('lost'));
        badGET++;
        return Promise.resolve(resp({pin: ['alpha']}));
      };
      saveEdit('pin', 'alpha');
      await new Promise(r => setTimeout(r, 400));
      out.malformedReconcileBlocks = editUnconfirmed === true && canEdit() === false && badGET === 2;
      editUnconfirmed = false;
      // payload validity mirrors the server: code points, UTF-16 scalar values, 64 KiB cap
      const em = String.fromCodePoint(0x1F600);
      const okGroup = {};
      for (let i = 0; i < 100; i++) okGroup['k' + i] = 'v'.repeat(100);
      const hugeGroup = {};
      for (let i = 0; i < 400; i++) hugeGroup['k' + i] = 'v'.repeat(200);
      out.validCfgEdges = validEditCfg({pin: ['a'], group: {g: em.repeat(101)}}) === true
        && validEditCfg({pin: ['a'], group: {g: em.repeat(201)}}) === false
        && validEditCfg({pin: ['a'], group: {g: String.fromCharCode(0xD800)}}) === false
        && validEditCfg({pin: ['a'], group: okGroup}) === true
        && validEditCfg({pin: ['a'], group: hugeGroup}) === false;
      // entering unconfirmed immediately locks mounted controls to the published projection
      S = JSON.parse(JSON.stringify(S || D2));
      S.projects = S.projects.map(p => p.name === 'alpha' ? Object.assign({}, p, {group: 'PUB'}) : p);
      const li = {dataset: {name: 'alpha'}, disabled: false, value: 'DRAFT'};
      const lb = {dataset: {name: 'alpha'}, disabled: false};
      const prevQ = nodes.grid.querySelectorAll;
      nodes.grid.querySelectorAll = sel => sel === '.einput' ? [li] : sel === '.ebtn' ? [lb] : [];
      lockEditorToPublished();
      nodes.grid.querySelectorAll = prevQ;
      out.lockedToPublished = li.disabled === true && lb.disabled === true && li.value === 'PUB';
      // the unconfirmed warning survives until the recovery state is actually painted
      apiReady = true; editUnconfirmed = true; editPainted = false; clearFlashOnPaint = true;
      winL.pointerdown[0]();
      applyEdit({pin: ['alpha'], group: {}});
      out.flashHeldUntilPaint = clearFlashOnPaint === true;
      winL.pointerup[0]();
      await tick();
      out.flashClearedOnPaint = clearFlashOnPaint === false && editPainted === true;
      // a committed draft from a painted enabled field is admitted across a deferred repaint
      apiReady = true; editUnconfirmed = false; editPainted = true;
      const focusInp = {tagName: 'INPUT'};
      document.activeElement = focusInp;
      nodes.grid.contains = x => x === focusInp;
      editCfg = {pin: [], group: {}};
      let draftPost = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST'){ draftPost = JSON.parse(opts.body); return Promise.resolve(resp({pin: ['alpha'], group: {'alpha': 'NEW'}})); }
        return Promise.resolve(resp({pin: ['alpha'], group: {}}));
      };
      applyEdit({pin: ['alpha'], group: {}});
      out.draftAdmitted = canEdit() === true && deferredRender === true;
      const dinp = {dataset: {name: 'alpha'}, value: ' NEW ', closest: sel => sel === '.einput' ? dinp : null};
      const dSave = {dataset: {name: 'alpha', action: 'group'}, closest: sel => sel === '.ebtn' ? dSave : null};
      const qPrev = nodes.grid.querySelectorAll;
      nodes.grid.querySelectorAll = sel => sel === '.einput' ? [dinp] : qPrev.call(nodes.grid, sel);
      nodes.grid.__l.click[0]({target: dSave, stopPropagation(){}, preventDefault(){}});
      nodes.grid.querySelectorAll = qPrev;
      await tick();
      out.draftPosted = !!draftPost && draftPost.action === 'group' && draftPost.value === 'NEW';
      document.activeElement = null;
      nodes.grid.contains = () => false;
      docL.focusout[0]();
      // an older poll cannot replace the newest pending snapshot while focus defers painting
      const D3 = JSON.parse(JSON.stringify(D2));
      D3.generated_at = '2026-01-02T05:06:07+00:00';
      D3.projects.push(Object.assign({}, D.projects[0], {name: 'gamma', path: '/tmp/gamma'}));
      document.activeElement = {tagName: 'INPUT'};
      nodes.grid.contains = () => true;
      applyStatus(D3);
      applyStatus(D2);
      document.activeElement = null;
      nodes.grid.contains = () => false;
      docL.focusout[0]();
      out.pendingGenFence = S.generated_at === D3.generated_at && nodes.grid.innerHTML.includes('data-key=\"/tmp/gamma\"');
      // own-property group lookup: a project named 'constructor' shows blank, not Object
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {}};
      const conP = Object.assign({}, m.projects.find(p => p.name === 'alpha'), {name: 'constructor'});
      const dCon = detailHtml(conP);
      out.ownGroupOnly = !dCon.includes('native code') && dCon.includes('value=\"\"');
      // own '__proto__' key is counted in the canonical 64 KiB byte parity check
      const protoGroup = Object.create(null);
      protoGroup['__proto__'] = 'a'.repeat(200);
      let pidx = 0;
      while (new TextEncoder().encode(JSON.stringify({pin: [], group: protoGroup})).length <= 64 * 1024){
        protoGroup['k' + pidx] = 'b'.repeat(200); pidx++;
      }
      const overCfg = JSON.parse(JSON.stringify({pin: [], group: protoGroup}));
      const underCfg = JSON.parse(JSON.stringify({pin: [], group: protoGroup}));
      delete underCfg.group['k' + (pidx - 1)];
      out.protoSizeParity = validEditCfg(overCfg) === false && validEditCfg(underCfg) === true
        && typeof overCfg.group['__proto__'] === 'string';
      // keyboard focus landing on another grid control survives the deferred repaint
      apiReady = true; editUnconfirmed = false; editPainted = true;
      const inpF = {tagName: 'INPUT'};
      document.activeElement = inpF;
      nodes.grid.contains = x => x === inpF;
      const D4 = JSON.parse(JSON.stringify(D3));
      D4.generated_at = '2026-06-01T00:00:00+00:00';
      applyStatus(D4);
      const destBtn = {tagName: 'BUTTON', dataset: {name: 'alpha', action: 'pin'},
        classList: {contains: c => c === 'ebtn'}, disabled: false, focus(){ destBtn.focused = true; }};
      document.activeElement = destBtn;
      nodes.grid.contains = x => x === destBtn;
      let focusLookups = 0;
      nodes.grid.querySelectorAll = sel => { if (sel === '.ebtn'){ focusLookups++; return [destBtn]; } return []; };
      docL.focusout[0]({relatedTarget: destBtn});
      out.focusDeferred = S.generated_at !== D4.generated_at;
      await new Promise(r => setTimeout(r, 10));
      nodes.grid.querySelectorAll = prevQ;
      out.focusRestored = destBtn.focused === true && S.generated_at === D4.generated_at && focusLookups > 0;
      // save acknowledgment repaint preserves sibling-control focus and open disclosures
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {}};
      const pinBtn = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'}, dataset: {name: 'alpha', action: 'pin'}};
      document.activeElement = pinBtn;
      nodes.grid.contains = () => false;
      const newPinBtn = {classList: {contains: c => c === 'ebtn'}, dataset: {name: 'alpha', action: 'unpin'},
        disabled: false, focus(){ newPinBtn.focused = true; }};
      let ackLookups = 0;
      const origPublish = publishGrid;
      let sawFolds = null;
      publishGrid = (view, folds) => { sawFolds = folds; origPublish(view, folds); };
      nodes.grid.querySelectorAll = sel => {
        if (sel === '.detail details[open]') return [{dataset: {fold: 'done'}}];
        if (sel === '.ebtn'){ ackLookups++; return [newPinBtn]; }
        return [];
      };
      applyEdit({pin: ['alpha'], group: {}});
      publishGrid = origPublish;
      nodes.grid.querySelectorAll = prevQ;
      out.ackPreservesFocus = newPinBtn.focused === true && ackLookups > 0;
      out.ackPreservesFolds = sawFolds instanceof Set && sawFolds.has('done');
      // Tab transfer to a session row survives a deferred poll repaint
      const D5 = JSON.parse(JSON.stringify(D4));
      D5.generated_at = '2026-07-01T00:00:00+00:00';
      const inpS = {tagName: 'INPUT'};
      document.activeElement = inpS;
      nodes.grid.contains = x => x === inpS;
      const D6 = JSON.parse(JSON.stringify(D5));
      D6.generated_at = '2026-07-02T00:00:00+00:00';
      applyStatus(D6);
      const row = {classList: {contains: c => c === 'srow'}, dataset: {sid: 'hermes|r1'}};
      document.activeElement = row;
      nodes.grid.contains = x => x === row;
      const rowFold = {open: false, parentElement: null};
      const newRow = {classList: {contains: c => c === 'srow'}, dataset: {sid: 'hermes|r1'},
        disabled: false, closest: sel => sel === 'details' ? rowFold : null,
        focus(){ newRow.focused = true; }};
      nodes.grid.querySelectorAll = sel => sel === '.srow' ? [newRow] : [];
      docL.focusout[0]({relatedTarget: row});
      await new Promise(r => setTimeout(r, 10));
      nodes.grid.querySelectorAll = prevQ;
      out.rowFocusRestored = newRow.focused === true && rowFold.open === true && S.generated_at === D6.generated_at;
      // a hydrated tab adopts fresh authoritative overrides on a poll
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {'alpha': 'OLD'}};
      document.activeElement = null;
      nodes.grid.contains = () => false;
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        return Promise.resolve(resp({pin: [], group: {'alpha': 'NEW'}}));
      };
      await poll();
      out.hydratedRefresh = editCfg.group.alpha === 'NEW' && nodes.grid.innerHTML.includes('>NEW<');
      // A focused draft defers adoption, not the authority read.
      const focusDraft = {tagName: 'INPUT'};
      document.activeElement = focusDraft;
      nodes.grid.contains = x => x === focusDraft;
      let overrideReads = 0;
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        overrideReads++;
        return Promise.resolve(resp({pin: [], group: {'alpha': 'OTHER'}}));
      };
      await poll();
      out.draftDefersAdoption = overrideReads === 1 && editCfg.group.alpha === 'NEW';
      document.activeElement = null;
      nodes.grid.contains = () => false;
      // an in-flight save fences the refresh read
      overrideReads = 0;
      const saveP = [];
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => saveP.push(res));
        overrideReads += 1000;
        return Promise.resolve(resp({pin: [], group: {'alpha': 'STALE'}}));
      };
      saveEdit('group', 'alpha', 'KEEP');
      await tick();
      await resyncEdit();
      out.saveFencesRead = saveP.length === 1 && overrideReads === 0 && editCfg.group.alpha === 'NEW';
      saveP[0](resp({pin: [], group: {'alpha': 'KEEP'}}));
      await tick();
      out.saveApplied = editCfg.group.alpha === 'KEEP';
      // an older publication cannot roll back the acknowledged local edit
      const D7 = JSON.parse(JSON.stringify(D6));
      D7.generated_at = '2026-07-03T00:00:00+00:00';
      D7.overrides = {pin: [], group: {'alpha': 'PREV'}};
      applyStatus(D7);
      out.noRollback = nodes.grid.innerHTML.includes('>KEEP<') && !nodes.grid.innerHTML.includes('>PREV<');
      // Done disclosure keys are scoped per project: a same-project repaint keeps them, a
      // switch to another project never opens its fold.
      const tdDemo = {file: '/tmp/alpha/docs/TODO.md', done: 1, open: 0, total: 1, pct: 100,
        items: [{done: true, text: 'd'}]};
      const fA = todoList(tdDemo, JSON.stringify(['/tmp/alpha', 'done']));
      const fB = todoList(tdDemo, JSON.stringify(['/tmp/beta', 'done']));
      out.doneFoldScoped = fA.includes('&quot;/tmp/alpha&quot;') && !fA.includes('/tmp/beta')
        && fB.includes('&quot;/tmp/beta&quot;');
      const dA = {dataset: {fold: JSON.stringify(['/tmp/alpha', 'done'])}, open: false, querySelector: () => null};
      const dB = {dataset: {fold: JSON.stringify(['/tmp/beta', 'done'])}, open: false, querySelector: () => null};
      const savedGrid = nodes.grid.innerHTML;
      nodes.grid.querySelectorAll = sel => sel === '.detail details' ? [dA, dB] : [];
      publishGrid({html: '<div></div>', count: 'x'}, new Set([JSON.stringify(['/tmp/alpha', 'done'])]));
      nodes.grid.querySelectorAll = prevQ;
      nodes.grid.innerHTML = savedGrid;
      out.switchFoldScoped = dA.open === true && dB.open === false;
      // Scratch promotion and re-folding carry the selected project and its focus
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {}};
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-01T00:00:00+00:00';
      expanded = '__scratch__';
      const scrBtn = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'scratchy', key: '/private/tmp/scratchy', action: 'pin'}};
      document.activeElement = scrBtn;
      nodes.grid.contains = () => false;
      const unpinBtn = {classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'scratchy', key: '/private/tmp/scratchy', action: 'unpin'},
        disabled: false, focus(){ unpinBtn.focused = true; }};
      render();  // frame the Scratch source before the direct acknowledgment
      nodes.grid.querySelectorAll = sel => sel === '.ebtn' ? [unpinBtn] : [];
      applyEdit({pin: ['scratchy'], group: {}}, {action: 'pin', key: scrBtn.dataset.key, epoch: viewEpoch});
      out.scratchPromoteCarried = expanded === '/private/tmp/scratchy' && unpinBtn.focused === true
        && nodes.grid.innerHTML.includes('data-key=\"/private/tmp/scratchy\"');
      expanded = '/private/tmp/scratchy';
      const unpinFocus = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'scratchy', key: '/private/tmp/scratchy', action: 'unpin'}};
      document.activeElement = unpinFocus;
      const pinBtn2 = {classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'scratchy', key: '/private/tmp/scratchy', action: 'pin'},
        disabled: false, focus(){ pinBtn2.focused = true; }};
      nodes.grid.querySelectorAll = sel => sel === '.ebtn' ? [pinBtn2] : [];
      applyEdit({pin: [], group: {}}, {action: 'unpin', key: scrBtn.dataset.key, epoch: viewEpoch});
      nodes.grid.querySelectorAll = prevQ;
      out.scratchRefoldCarried = expanded === '__scratch__' && pinBtn2.focused === true
        && nodes.grid.innerHTML.includes('__scratch__');
      // promotion from a search-matched Scratch fold keeps the destination card mounted
      const D8 = JSON.parse(JSON.stringify(D));
      D8.generated_at = '2026-08-02T00:00:00+00:00';
      D8.projects.push(Object.assign({}, D.projects[0], {name: 'zzz', path: '/private/tmp/zzz'}));
      S = D8;
      q.value = 'scratch';
      expanded = '__scratch__';
      editCfg = {pin: [], group: {}};
      apiReady = true; editUnconfirmed = false; editPainted = true;
      const qBtn = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'zzz', key: '/private/tmp/zzz', action: 'pin'}};
      document.activeElement = qBtn;
      nodes.grid.contains = () => false;
      render();
      const qUnpin = {classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'zzz', key: '/private/tmp/zzz', action: 'unpin'},
        disabled: false, focus(){ qUnpin.focused = true; }};
      nodes.grid.querySelectorAll = sel => sel === '.ebtn' ? [qUnpin] : [];
      fetchImpl = (url, opts) => Promise.resolve(resp({pin: ['zzz'], group: {}}));
      saveEdit('pin', 'zzz', undefined, '/private/tmp/zzz');
      await tick();
      nodes.grid.querySelectorAll = prevQ;
      q.value = '';
      out.searchPromotionCarried = expanded === '/private/tmp/zzz' && qUnpin.focused === true
        && nodes.grid.innerHTML.includes('data-key=\"/private/tmp/zzz\"')
        && nodes.grid.innerHTML.includes('data-action=\"unpin\"');
      // an explicit search/filter change clears the handoff exception
      q.value = 'nomatch-zzz';
      nodes.q.__l.input[0]();
      out.handoffClearedOnSearch = !nodes.grid.innerHTML.includes('/private/tmp/zzz')
        && nodes.count.textContent.includes('0 of');
      // ordinary expanded cards still obey search and state filters (no handoff in progress)
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-03T00:00:00+00:00';
      expanded = '/tmp/alpha';
      viewChanged();
      q.value = 'nomatch-zzz';
      render();
      out.filterStillHides = !nodes.grid.innerHTML.includes('data-key=\"/tmp/alpha\"')
        && nodes.count.textContent.includes('0 of');
      q.value = '';
      // a held Unpin acknowledgment must not recreate the reveal after a search change
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-04T00:00:00+00:00';
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      document.activeElement = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'scratchy', key: '/private/tmp/scratchy', action: 'unpin'}};
      nodes.grid.contains = () => false;
      q.value = '';
      viewChanged();
      render();
      let heldAck = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => { heldAck = res; });
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      q.value = 'nomatch-zzz';
      nodes.q.__l.input[0]();
      out.heldAckSearchHidden = nodes.count.textContent.includes('0 of');
      heldAck(resp({pin: [], group: {}}));
      await tick();
      out.heldAckSearchStaysHidden = nodes.count.textContent.includes('0 of')
        && !nodes.grid.innerHTML.includes('__scratch__');
      q.value = '';
      // ...and after a state-filter change, even with an unrelated running Scratch member
      const D9 = JSON.parse(JSON.stringify(D));
      D9.generated_at = '2026-08-05T00:00:00+00:00';
      D9.projects.push(Object.assign({}, D.projects[0], {name: 'other', path: '/private/tmp/other-p', running: 1}));
      S = D9;
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      listFilter.value = 'all';
      viewChanged();
      render();
      let heldAck2 = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => { heldAck2 = res; });
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      listFilter.value = 'running';
      q.value = 'nomatch-zzz';
      nodes.listFilter.__l.change[0]();
      heldAck2(resp({pin: [], group: {}}));
      await tick();
      out.heldAckStateFilterHidden = foldedRevealKey === null
        && !nodes.grid.innerHTML.includes('__scratch__')
        && nodes.count.textContent.includes('0 of');
      listFilter.value = 'all';
      q.value = '';
      viewChanged();
      render();
      // state-filter-only held ack (no search change) also stays hidden
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-06T00:00:00+00:00';
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      q.value = '';
      listFilter.value = 'all';
      viewChanged();
      render();
      let heldAck3 = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => { heldAck3 = res; });
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      listFilter.value = 'running';
      nodes.listFilter.__l.change[0]();
      heldAck3(resp({pin: [], group: {}}));
      await tick();
      out.heldAckStateOnlyHidden = foldedRevealKey === null
        && !nodes.grid.innerHTML.includes('__scratch__')
        && nodes.count.textContent.includes('0 of');
      listFilter.value = 'all';
      viewChanged();
      render();
      // a deferred status paint carries the original action epoch (held ack + pointer + poll)
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-07T00:00:00+00:00';
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      q.value = '';
      viewChanged();
      render();
      let heldAck4 = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => { heldAck4 = res; });
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      q.value = 'nomatch-zzz';
      nodes.q.__l.input[0]();
      winL.pointerdown[0]();
      const D10 = JSON.parse(JSON.stringify(D));
      D10.generated_at = '2026-08-08T00:00:00+00:00';
      applyStatus(D10);
      heldAck4(resp({pin: [], group: {}}));
      await tick();
      winL.pointerup[0]();
      await new Promise(r => setTimeout(r, 10));
      out.deferredAckHidden = nodes.count.textContent.includes('0 of')
        && !nodes.grid.innerHTML.includes('__scratch__');
      q.value = '';
      viewChanged();
      render();
      // a background poll's unpin (another client) never grants a reveal
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-09T00:00:00+00:00';
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      q.value = 'nomatch-zzz';
      viewChanged();
      render();
      fetchImpl = (url, opts) => {
        if (url === 'status.json') return Promise.reject(new Error('no poll'));
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      await poll();
      out.backgroundUnpinHidden = nodes.count.textContent.includes('0 of')
        && !nodes.grid.innerHTML.includes('__scratch__')
        && foldedRevealKey === null;
      q.value = '';
      viewChanged();
      render();
      // an unrelated eligible Scratch member cannot grant a reveal for the unpinned project
      const D11 = JSON.parse(JSON.stringify(D));
      D11.generated_at = '2026-08-10T00:00:00+00:00';
      D11.projects.push(Object.assign({}, D.projects[0], {name: 'other', path: '/private/tmp/other-p', running: 1}));
      S = D11;
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      listFilter.value = 'running';       // moving project (idle) fails the state filter
      q.value = 'zzznomatch';             // eligible running sibling 'other' fails the search
      viewChanged();
      render();
      fetchImpl = (url, opts) => Promise.resolve(resp({pin: [], group: {}}));
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      out.unrelatedNoReveal = foldedRevealKey === '/private/tmp/scratchy'
        && !nodes.grid.innerHTML.includes('__scratch__')
        && !nodes.grid.innerHTML.includes('/private/tmp/scratchy')
        && nodes.count.textContent.includes('0 of');
      listFilter.value = 'all';
      q.value = '';
      viewChanged();
      render();
      // a recovery read after a failed POST never grants a reveal (another client's pin)
      S = JSON.parse(JSON.stringify(D8));
      S.generated_at = '2026-08-11T00:00:00+00:00';
      apiReady = true; editUnconfirmed = false; editPainted = true;
      editCfg = {pin: [], group: {}};
      expanded = '__scratch__';
      q.value = 'scratch';
      viewChanged();
      document.activeElement = {tagName: 'BUTTON', classList: {contains: c => c === 'ebtn'},
        dataset: {name: 'zzz', key: '/private/tmp/zzz', action: 'pin'}};
      nodes.grid.contains = () => false;
      render();
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return Promise.resolve({ok: false, status: 500, json: async () => ({})});
        return Promise.resolve(resp({pin: ['zzz'], group: {}}));
      };
      saveEdit('pin', 'zzz', undefined, '/private/tmp/zzz');
      await tick();
      out.recoveryNoReveal = lastRevealCtx === null
        && !nodes.grid.innerHTML.includes('data-key=\"/private/tmp/zzz\"');
      q.value = '';
      viewChanged();
      render();
      // ack context is consumed by its first paint even when the selected project vanished
      S = JSON.parse(JSON.stringify(D));
      S.generated_at = '2026-08-12T00:00:00+00:00';
      editCfg = {pin: ['scratchy'], group: {}};
      expanded = '/private/tmp/scratchy';
      q.value = 'nomatch-zzz';
      viewChanged();
      render();
      let heldAck6 = null;
      fetchImpl = (url, opts) => {
        if (opts && opts.method === 'POST') return new Promise(res => { heldAck6 = res; });
        return Promise.resolve(resp({pin: [], group: {}}));
      };
      saveEdit('unpin', 'scratchy', undefined, '/private/tmp/scratchy');
      await tick();
      const S2 = JSON.parse(JSON.stringify(D));
      S2.generated_at = '2026-08-13T00:00:00+00:00';
      S2.projects = S2.projects.filter(p => p.name !== 'scratchy');
      applyStatus(S2);                          // selected project removed from the snapshot
      heldAck6(resp({pin: [], group: {}}));     // ack paints with no move
      await tick();
      out.firstPaintConsumed = lastRevealCtx === null;
      const S3 = JSON.parse(JSON.stringify(D));
      S3.generated_at = '2026-08-14T00:00:00+00:00';
      applyStatus(S3);                          // project reintroduced later
      await tick();
      out.ackCtxConsumed = lastRevealCtx === null
        && !nodes.grid.innerHTML.includes('__scratch__')
        && nodes.count.textContent.includes('0 of');
      q.value = '';
      viewChanged();
      render();
      listFilter.value = 'all';
      q.value = '';
      viewChanged();
      render();
      // Unfiltered recovery must adopt the pin without following it.
      S = D8; expanded = SCRATCH_KEY; document.activeElement = qBtn;
      applyEdit({pin: [], group: {}});
      qUnpin.focused = false;
      nodes.grid.querySelectorAll = sel => sel === '.ebtn' ? [qUnpin] : [];
      fetchImpl = (url, opts) => Promise.resolve(opts && opts.method === 'POST'
        ? {ok: false, status: 500} : resp({pin: ['zzz'], group: {}}));
      saveEdit('pin', 'zzz', undefined, qBtn.dataset.key);
      await tick();
      nodes.grid.querySelectorAll = prevQ;
      out.recoveryStayed = expanded === SCRATCH_KEY && !qUnpin.focused
        && modelHasIn(model, 'projects', qBtn.dataset.key);
      expanded = qBtn.dataset.key; document.activeElement = qUnpin;
      render();
      applyEdit({pin: [], group: {}});
      out.backgroundStayed = expanded === qBtn.dataset.key;
      let pollDay = 14;
      const pollSnapshot = data => applyStatus({...data,
        generated_at: `2026-08-${++pollDay}T00:00:00+00:00`});
      for (const action of ['pin', 'unpin']){
        const pinning = action === 'pin', key = qBtn.dataset.key;
        q.value = pinning ? 'scratch' : 'nomatch-zzz';
        viewChanged();
        expanded = pinning ? SCRATCH_KEY : key;
        document.activeElement = pinning ? qBtn : qUnpin;
        const ctx = {action, key, epoch: viewEpoch};
        const cfg = {pin: pinning ? ['zzz'] : [], group: {}};
        const reveal = () => pinning ? pinnedRevealKey : foldedRevealKey;
        S = D; render();  // zzz absent from the previous frame
        S = D8; applyEdit(cfg, ctx);
        out[action + 'Missing'] = reveal() === null && nodes.count.textContent.startsWith(pinning ? '1 of' : '0 of');
        expanded = pinning ? SCRATCH_KEY : key;
        applyEdit({pin: pinning ? [] : ['zzz'], group: {}});
        applyEdit(cfg, ctx);
        const granted = reveal() === key;
        S = D; render();
        const expired = reveal() === null;
        S = D8; render();
        out[action + 'Expired'] = granted && expired && !nodes.grid.innerHTML.includes(key);
        const destination = pinning ? key : SCRATCH_KEY;
        expanded = pinning ? SCRATCH_KEY : key;
        applyEdit({pin: pinning ? [] : ['zzz'], group: {}});
        applyEdit(cfg, ctx);
        const followed = reveal() === key && expanded === destination;
        const omitted = pollSnapshot(D) && expanded === null;
        q.value = ''; viewChanged();
        const restored = pollSnapshot(D8);
        out[action + 'Collapsed'] = followed && omitted && restored && expanded === null
          && nodes.grid.innerHTML.includes(`data-key="${destination}"`)
          && !nodes.grid.innerHTML.includes('role="region"');

        // Repeat the handoff, then explicitly close and reopen the same tile.
        expanded = pinning ? SCRATCH_KEY : key;
        applyEdit({pin: pinning ? [] : ['zzz'], group: {}});
        applyEdit(cfg, {action, key, epoch: viewEpoch});
        const handed = reveal() === key && expanded === destination;
        const tile = {dataset: {key: destination}, closest: sel => sel === '.tile' ? tile : null};
        const clickTile = () => nodes.grid.__l.click.forEach(fn => fn({target: tile}));
        clickTile();
        const closed = expanded === null;
        clickTile();
        const selected = expanded === destination && pollSnapshot(D);
        const returned = pollSnapshot(D8);
        out[action + 'Selected'] = handed && closed && selected && returned && expanded === destination
          && nodes.grid.innerHTML.includes('role="region"');
      }
      // The last click independently selected Scratch. Leave no folded sibling.
      const empty = {...D, projects: D.projects.filter(p => p.name === 'alpha')};
      const sole = {...D8, projects: D8.projects.filter(p => p.name !== 'scratchy')};
      const scratchMounted = () => nodes.grid.innerHTML.includes('data-key="__scratch__"');
      const scratchOpen = () => nodes.grid.innerHTML.includes('aria-label="Scratch details"');
      out.scratchEmpty = pollSnapshot(sole) && model.scratchProjects.length === 1 && scratchOpen()
        && pollSnapshot(empty) && expanded === SCRATCH_KEY && !scratchMounted() && !scratchOpen();
      out.scratchReturned = pollSnapshot(sole) && expanded === SCRATCH_KEY && scratchMounted() && scratchOpen();
      document.activeElement = qBtn;
      applyEdit({pin: ['zzz'], group: {}});
      out.backgroundPromotion = expanded === SCRATCH_KEY && !scratchMounted();
      console.log(JSON.stringify(out));
    })();'''
    out = json.loads(subprocess.check_output(['node', '-e', js, json.dumps(data)]))
    assert out['scratchInProjects'] and out['scratchFolded'] == 0 and out['alphaGroup'] == 'A'
    assert out['renderPinned'] and out['gridGroup'] and out['unpinRender'] and out['btnAction']
    assert out['firstOnly'] and out['secondIssued']
    assert out['afterFirst'] == {'pin': ['alpha'], 'group': {}}
    assert out['afterBoth'] == {'pin': ['alpha'], 'group': {'alpha': 'B'}} and out['failKeeps']
    assert out['boundAction']
    assert out['focusRenderHeld'] and out['focusFlushed']
    assert out['deferredRenderHeld'] and out['deferredPollHeld'] and out['flushed']
    assert out['reconcilePosted'] and out['reconcileGet'] and out['reconcileApplied']
    assert out['reconcileFenced'] and out['queuedAfterReconcile']
    assert out['unchangedHeld'] and out['unchangedFlushPainted']
    assert out['escapeClosed'] and out['escapeNoSave']
    assert out['staticReadOnly'] and out['editableWhenReady']
    assert out['unconfirmed'] and out['disabledWhenUnconfirmed'] and out['guarded'] and out['recovered']
    assert all(out['authorityLost']), out['authorityLost']
    interaction = {k: out[k] for k in ('focusFresh', 'focusLost', 'pressLost', 'pressHeads', 'pressFlush', 'pressClick')}
    assert all(interaction.values()), interaction
    assert out['pressSections'] == [[True, True], [True, True]], out['pressSections']
    assert out['lineHeads'] == [True, True], out['lineHeads']
    assert all(out['authorityBack']), out['authorityBack']
    assert out['failedReadFenced'] and out['latestSaved']
    assert out['resyncSingle'] and out['resyncApplied']
    assert out['invalidCfg'] and out['partialIgnored']
    assert out['guardUntilPainted'] and out['paintedAllows']
    assert out['initial409'] and out['hydrateRetried']
    assert out['publishedField']
    assert out['readFence'] and out['readFenceApplied']
    assert out['malformedReconcileBlocks']
    assert out['validCfgEdges']
    assert out['lockedToPublished'] and out['flashHeldUntilPaint'] and out['flashClearedOnPaint']
    assert out['draftAdmitted'] and out['draftPosted']
    assert out['pendingGenFence']
    assert out['ownGroupOnly']
    assert out['protoSizeParity']
    assert out['focusDeferred'] and out['focusRestored']
    assert out['ackPreservesFocus'] and out['ackPreservesFolds']
    assert out['rowFocusRestored']
    assert out['hydratedRefresh'] and out['draftDefersAdoption']
    assert out['saveFencesRead'] and out['saveApplied']
    assert out['noRollback']
    assert out['doneFoldScoped'] and out['switchFoldScoped']
    assert out['scratchPromoteCarried'] and out['scratchRefoldCarried']
    assert out['searchPromotionCarried']
    assert out['handoffClearedOnSearch'] and out['filterStillHides']
    assert out['heldAckSearchHidden'] and out['heldAckSearchStaysHidden']
    assert out['heldAckStateFilterHidden']
    assert out['heldAckStateOnlyHidden'] and out['deferredAckHidden']
    assert out['backgroundUnpinHidden'] and out['unrelatedNoReveal']
    assert out['recoveryNoReveal'] and out['ackCtxConsumed']
    failed = [k for k in ('firstPaintConsumed', 'recoveryStayed', 'backgroundStayed',
                          'scratchEmpty', 'scratchReturned', 'backgroundPromotion',
                          'pinMissing', 'unpinMissing', 'pinExpired', 'unpinExpired',
                          'pinCollapsed', 'unpinCollapsed', 'pinSelected', 'unpinSelected') if not out[k]]
    assert not failed, failed


def test_load_overrides_replaces_pin_and_group():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'overrides.json'
        p.write_text(json.dumps({'pin': ['b'], 'group': {'b': 'G'}}))
        out = collect.load_overrides(p)
        assert out == {'pin': ['b'], 'group': {'b': 'G'}}
        assert collect.load_overrides(Path(d) / 'missing.json') is None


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


COLLAPSE_KEY = 'agent-dashboard.collapsed'


def _collapse_sid(group):
    return 'group:' + '-'.join(format(ord(c), 'x') for c in group)


def _section_snapshot():
    todo = {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
            'first_open': None, 'items_truncated': False, 'items': []}

    def proj(name, group='', pin=None):
        p = {'name': name, 'path': '/tmp/' + name, 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0, 'todo': dict(todo), 'hermes': [], 'codex': []}
        if group:
            p['group'] = group
        if pin is not None:
            p['pin'] = pin
        return p

    return {
        'generated_at': '2026-01-02T03:04:05+00:00',
        'window_days': 7,
        'errors': [],
        'totals': {'projects': 9, 'hermes_sessions': 0, 'codex_sessions': 0, 'running': 0,
                   'todo_done': 0, 'todo_total': 0},
        'projects': [
            proj('loose1'),
            proj('alpha', 'Work/Alpha'),
            proj('deep', 'Work/Alpha/Deep'),
            proj('beta', 'Work/Beta'),
            proj('beta2', ' Work / Beta '),
            proj('root', 'Work'),
            proj('solo', 'Solo'),
            proj('loose2'),
            proj('pinned', 'Work/Alpha', pin=0),
        ],
    }


def _run_template_node(html, body, data, extra_args=(), prefix=''):
    _require_node()
    script = html.split('<script>')[1].split('</script>')[0]
    stub = '''const nodes = {'status-data':{textContent:process.argv[1]}};
    function el(id){
      const e = {id, textContent:'', innerHTML:'', hidden:false, scrollTop:0, __l:{},
        querySelectorAll(){return [];}, querySelector(){return null;}, contains(){return false;},
        classList:{add(){},remove(){},toggle(){},contains(){return false;}}};
      e.addEventListener = (t,f) => { (e.__l[t] ??= []).push(f); };
      return e;
    }
    const docL = {}, winL = {};
    const document = {getElementById:id => nodes[id] ??= el(id),
      addEventListener(t,f){ (docL[t] ??= []).push(f); }, activeElement: null};
    document.getElementById('listFilter').value = 'all';
    document.getElementById('sort').value = 'recent';
    const window = {scrollY:0, scrollTo(){}, addEventListener(t,f){ (winL[t] ??= []).push(f); }};
    const location = {pathname:'/'};
    const setInterval = () => 0;
    let fetchImpl = () => Promise.reject(new Error('no network'));
    const fetch = (...args) => fetchImpl(...args);
    ''' + prefix + script + '\n' + body
    try:
        out = subprocess.run(['node', '-e', stub, json.dumps(data), *extra_args],
                             check=True, capture_output=True, text=True, timeout=30)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(f'node failed ({exc.returncode}): {exc.stderr[-2000:]}') from None
    return json.loads(out.stdout)


HEADS_RE = (r'/<button class="ghead"[^>]*data-kind="([^"]+)"[^>]*data-group="([^"]+)"[^>]*'
            r'data-sid="([^"]+)"[^>]*data-depth="(\d+)"[^>]*aria-expanded="(true|false)"[^>]*>([^<]*)</g')


def _parse_heads_js():
    return ('''const parseHeads = h => {
  const res = [];
  const re = ''' + HEADS_RE + ''';
  let m;
  while ((m = re.exec(h))) res.push({kind: m[1], group: m[2], sid: m[3], depth: +m[4], open: m[5], text: m[6]});
  return res;
};
''')


def test_template_subgroup_sections():
    data = _section_snapshot()
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    body = _parse_heads_js() + r'''
const out = {};
const g1 = nodes.grid.innerHTML;
out.heads = parseHeads(g1).map(h => [h.kind, h.text, h.depth, h.sid, h.group]);
out.alphaSid = sectionId('group', 'Work/Alpha');
out.order = ['>Pinned<', 'data-key="/tmp/pinned"', '>Solo<', 'data-key="/tmp/solo"', '>Work<',
             'data-key="/tmp/root"', '>Alpha<', 'data-key="/tmp/alpha"', '>Deep<',
             'data-key="/tmp/deep"', '>Beta<', 'data-key="/tmp/beta"', 'data-key="/tmp/beta2"',
             '>Ungrouped<', 'data-key="/tmp/loose1"']
  .map(s => g1.indexOf(s));
out.orderedAsc = out.order.every((v, i, a) => v >= 0 && (i === 0 || v > a[i - 1]));
out.betaOnce = (g1.match(/>Beta</g) || []).length === 1;
const D = JSON.parse(process.argv[1]);
const flat = JSON.parse(JSON.stringify(D));
flat.generated_at = '2026-01-02T03:04:06+00:00';
flat.projects = flat.projects.map(p => Object.assign({}, p, {group: '', pin: null}));
out.flatApplied = applyStatus(flat);
const g2 = nodes.grid.innerHTML;
out.flatNoHead = !g2.includes('class="ghead"') && !g2.includes('>Ungrouped<')
  && g2.includes('data-key="/tmp/loose1"');
applyStatus(Object.assign({}, D, {generated_at: '2026-01-02T03:04:07+00:00'}));
const fakeHeads = [
  {dataset: {kind: 'group', group: 'Work/Alpha', sid: sectionId('group', 'Work/Alpha')}, classList: new Set()},
  {dataset: {kind: 'group', group: 'Work/Alpha/Deep', sid: sectionId('group', 'Work/Alpha/Deep')}, classList: new Set()},
  {dataset: {kind: 'group', group: 'Work/Ghost', sid: sectionId('group', 'Work/Ghost')}, classList: new Set()},
  {dataset: {kind: 'pinned', group: 'Pinned', sid: 'pinned'}, classList: new Set()},
  {dataset: {kind: 'ungrouped', group: 'Ungrouped', sid: 'ungrouped'}, classList: new Set()},
];
const prevQ = grid.querySelectorAll;
grid.querySelectorAll = sel => sel === '.ghead' ? fakeHeads : [];
lockEditorToPublished();
grid.querySelectorAll = prevQ;
out.stale = fakeHeads.map(h => h.classList.has('stale'));
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data)
    assert [h[:3] for h in out['heads']] == [
        ['pinned', 'Pinned', 0], ['group', 'Solo', 0], ['group', 'Work', 0],
        ['group', 'Alpha', 1], ['group', 'Deep', 2], ['group', 'Beta', 1],
        ['ungrouped', 'Ungrouped', 0],
    ], out['heads']
    assert out['heads'][3][3] == out['alphaSid'] and out['heads'][3][4] == 'Work/Alpha'
    assert out['heads'][4][4] == 'Work/Alpha/Deep'
    assert out['orderedAsc'] and out['betaOnce'] and out['flatApplied'] and out['flatNoHead']
    assert out['stale'] == [False, False, True, False, False], out['stale']


def test_template_subgroups_indent_by_grid_column():
    data = _section_snapshot()
    data['projects'].append({
        'name': 'deep5', 'path': '/tmp/deep5', 'running': 0, 'last_at': None,
        'hermes_total': 0, 'codex_total': 0,
        'todo': {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
                 'first_open': None, 'items_truncated': False, 'items': []},
        'hermes': [], 'codex': [], 'group': 'Work/A/B/C/D/E',
    })
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    body = _parse_heads_js() + r'''
const out = {};
const g = nodes.grid.innerHTML;
const heads = parseHeads(g);
const byGroup = {};
for (const h of heads) byGroup[h.group] = h;
out.depths = {
  Work: byGroup.Work.depth, 'Work/A': byGroup['Work/A'].depth,
  'Work/A/B': byGroup['Work/A/B'].depth, 'Work/A/B/C': byGroup['Work/A/B/C'].depth,
  'Work/A/B/C/D': byGroup['Work/A/B/C/D'].depth,
  'Work/A/B/C/D/E': byGroup['Work/A/B/C/D/E'].depth,
};
// Every grid item of a group section sits inside nested <div class="grp" data-depth=N>
// wrappers; walk the div tokens to report the wrapper depths around each heading/tile.
const events = [];
const tok = /<div\b[^>]*>|<\/div>/g;
let m;
while ((m = tok.exec(g))){
  if (m[0] === '</div>') events.push({i: m.index, close: true});
  else {
    const dm = m[0].match(/class="grp"[^>]*data-depth="(\d+)"/);
    events.push({i: m.index, depth: dm ? dm[1] : null});
  }
}
const stackAt = idx => {
  const st = [];
  for (const e of events){
    if (e.i > idx) break;
    if (e.close) st.pop(); else st.push(e.depth);
  }
  return st.filter(x => x !== null);
};
const posOfHead = group => g.search(new RegExp('data-group="' + group + '"'));
out.headStack = {};
for (const grp of ['Work','Work/A','Work/A/B','Work/A/B/C','Work/A/B/C/D','Work/A/B/C/D/E'])
  out.headStack[grp] = stackAt(posOfHead(grp));
const posOfKey = k => g.indexOf('data-key="' + k + '"');
out.tileStack = {
  work: stackAt(posOfKey('/tmp/root')),
  alpha: stackAt(posOfKey('/tmp/alpha')),
  deep: stackAt(posOfKey('/tmp/deep')),
  loose: stackAt(posOfKey('/tmp/loose1')),
};
out.inlineStyle = (g.match(/<button class="ghead"[^>]*style="[^"]*"/g) || []);
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data)
    assert out['depths'] == {
        'Work': 0, 'Work/A': 1, 'Work/A/B': 2, 'Work/A/B/C': 3,
        'Work/A/B/C/D': 4, 'Work/A/B/C/D/E': 5,
    }, out
    assert out['headStack'] == {
        'Work': ['0'], 'Work/A': ['0', '1'], 'Work/A/B': ['0', '1', '2'],
        'Work/A/B/C': ['0', '1', '2', '3'], 'Work/A/B/C/D': ['0', '1', '2', '3', '4'],
        'Work/A/B/C/D/E': ['0', '1', '2', '3', '4', '5'],
    }, out['headStack']
    assert out['tileStack'] == {
        'work': ['0'], 'alpha': ['0', '1'], 'deep': ['0', '1', '2'], 'loose': ['0'],
    }, out['tileStack']
    assert out['inlineStyle'] == [], out['inlineStyle']
    css = TEMPLATE.read_text(encoding='utf-8')
    assert '.ghead[data-depth=' not in css
    assert '.grp{grid-column:1/-1;display:grid;grid-template-columns:subgrid;gap:10px}' in css
    assert '.grp .grp{grid-column:2/-1}' in css


def test_template_pinned_group_without_other_groups_has_no_sections():
    def proj(name, group='', pin=None):
        p = {'name': name, 'path': '/tmp/' + name, 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0,
             'todo': {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
                      'first_open': None, 'items_truncated': False, 'items': []},
             'hermes': [], 'codex': []}
        if group:
            p['group'] = group
        if pin is not None:
            p['pin'] = pin
        return p

    def run(projects):
        data = _section_snapshot()
        data['projects'] = projects
        html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
        body = _parse_heads_js() + r'''
const out = {};
const g = nodes.grid.innerHTML;
out.heads = parseHeads(g).map(h => [h.kind, h.text, h.depth]);
out.pinnedTile = g.includes('data-key="/tmp/pinned"');
out.looseTiles = ['/tmp/loose1', '/tmp/loose2']
  .every(k => g.includes('data-key="' + k + '"'));
out.pinnedHeading = g.includes('>Pinned<');
out.ungroupedHeading = g.includes('>Ungrouped<');
console.log(JSON.stringify(out));
'''
        return _run_template_node(html, body, data)

    # (a) the only grouped project is pinned and nothing else is grouped:
    # no Pinned section and no Ungrouped heading; tiles render flat.
    a = run([proj('pinned', 'Work/Alpha', pin=0), proj('loose1'), proj('loose2')])
    assert a['heads'] == [], a
    assert a['pinnedTile'] and a['looseTiles'], a
    assert not a['pinnedHeading'] and not a['ungroupedHeading'], a

    # (b) an unpinned grouped project alongside the pinned one restores both sections
    b = run([proj('pinned', 'Work/Alpha', pin=0), proj('loose1'), proj('loose2'),
             proj('alpha', 'Work/Alpha')])
    assert ['pinned', 'Pinned', 0] in b['heads'], b
    assert ['ungrouped', 'Ungrouped', 0] in b['heads'], b


def test_template_sections_collapse_and_persist():
    data = _section_snapshot()
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    prefix = r'''
const __lsStore = new Map(Object.entries(JSON.parse(process.argv[2] || '{}')));
window.localStorage = {getItem: k => (__lsStore.has(k) ? __lsStore.get(k) : null),
  setItem: (k, v) => { __lsStore.set(k, String(v)); }};
function __lsDump(){ return Object.fromEntries(__lsStore); }
'''
    body = _parse_heads_js() + r'''
const out = {};
const has = k => nodes.grid.innerHTML.includes('data-key="' + k + '"');
const stored = () => JSON.parse(__lsDump()[COLLAPSE_KEY] || '[]');
const clickHead = sid => {
  const head = {dataset: {sid}, closest: sel => sel === '.ghead' ? head : null};
  for (const fn of grid.__l.click) fn({target: head, preventDefault(){}, stopPropagation(){}});
};
clickHead(sectionId('group', 'Work'));
out.work = {heads: parseHeads(nodes.grid.innerHTML).map(h => [h.kind, h.text, h.open]),
  root: has('/tmp/root'), alpha: has('/tmp/alpha'), beta: has('/tmp/beta'), deep: has('/tmp/deep'),
  alphaHead: nodes.grid.innerHTML.includes('>Alpha<'), betaHead: nodes.grid.innerHTML.includes('>Beta<'),
  deepHead: nodes.grid.innerHTML.includes('>Deep<'),
  solo: has('/tmp/solo'), loose: has('/tmp/loose1'), stored: stored()};
clickHead(sectionId('group', 'Work'));
out.workReopened = {root: has('/tmp/root'), alpha: has('/tmp/alpha'), deep: has('/tmp/deep'), stored: stored()};
clickHead(sectionId('group', 'Work/Alpha'));
out.alphaOnly = {root: has('/tmp/root'), alpha: has('/tmp/alpha'), beta: has('/tmp/beta'),
  deep: has('/tmp/deep'), deepHead: nodes.grid.innerHTML.includes('>Deep<'),
  workOpen: parseHeads(nodes.grid.innerHTML).find(h => h.text === 'Work').open,
  alphaOpen: parseHeads(nodes.grid.innerHTML).find(h => h.text === 'Alpha').open,
  stored: stored()};
clickHead(sectionId('group', 'Work/Alpha'));
clickHead('pinned');
out.pinnedClosed = {pinned: has('/tmp/pinned'), solo: has('/tmp/solo'),
  open: parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'pinned').open, stored: stored()};
clickHead('ungrouped');
out.ungroupedClosed = {loose1: has('/tmp/loose1'), loose2: has('/tmp/loose2'),
  open: parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'ungrouped').open, stored: stored()};
expanded = '/tmp/root';
render();
out.detailBefore = nodes.grid.innerHTML.includes('role="region"');
clickHead(sectionId('group', 'Work'));
out.detailCollapsed = !has('/tmp/root') && !nodes.grid.innerHTML.includes('role="region"')
  && expanded === '/tmp/root';
clickHead(sectionId('group', 'Work'));
out.detailRestored = has('/tmp/root') && nodes.grid.innerHTML.includes('role="region"');
expanded = null;
render();
pinnedRevealKey = expanded = '/tmp/pinned';
revealEpoch = viewEpoch;
render();
out.reveal = {pinned: has('/tmp/pinned'),
  open: parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'pinned').open,
  stored: stored(), pinnedRevealKey: pinnedRevealKey};
// an explicit collapse of the revealed section sticks across the next render/poll paint
clickHead('pinned');
out.revealCollapsed = {pinned: has('/tmp/pinned'), expanded: expanded,
  open: parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'pinned').open, stored: stored()};
render();
out.revealCollapseSticks = !has('/tmp/pinned')
  && parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'pinned').open === 'false';
// a fresh reveal instance opens it once again
expanded = null;
viewChanged();
render();
pinnedRevealKey = expanded = '/tmp/pinned';
revealEpoch = viewEpoch;
render();
out.revealAgain = {pinned: has('/tmp/pinned'),
  open: parseHeads(nodes.grid.innerHTML).find(h => h.kind === 'pinned').open, stored: stored()};
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data, extra_args=('{}',), prefix=prefix)
    work_sid, alpha_sid = _collapse_sid('Work'), _collapse_sid('Work/Alpha')
    assert out['work']['heads'] == [['pinned', 'Pinned', 'true'], ['group', 'Solo', 'true'],
                                    ['group', 'Work', 'false'], ['ungrouped', 'Ungrouped', 'true']], out['work']['heads']
    assert out['work']['root'] is False and out['work']['alpha'] is False and out['work']['beta'] is False
    assert out['work']['deep'] is False and out['work']['alphaHead'] is False
    assert out['work']['betaHead'] is False and out['work']['deepHead'] is False
    assert out['work']['solo'] and out['work']['loose']
    assert out['work']['stored'] == [work_sid]
    assert out['workReopened'] == {'root': True, 'alpha': True, 'deep': True, 'stored': []}, out['workReopened']
    assert out['alphaOnly'] == {'root': True, 'alpha': False, 'beta': True, 'deep': False,
                                'deepHead': False, 'workOpen': 'true', 'alphaOpen': 'false',
                                'stored': [alpha_sid]}, out['alphaOnly']
    assert out['pinnedClosed']['pinned'] is False and out['pinnedClosed']['solo']
    assert out['pinnedClosed']['open'] == 'false' and out['pinnedClosed']['stored'] == ['pinned']
    assert out['ungroupedClosed']['loose1'] is False and out['ungroupedClosed']['loose2'] is False
    assert out['ungroupedClosed']['open'] == 'false'
    assert out['ungroupedClosed']['stored'] == ['pinned', 'ungrouped']
    assert out['detailBefore'] and out['detailCollapsed'] and out['detailRestored']
    assert out['reveal']['pinned'] and out['reveal']['open'] == 'true'
    assert 'pinned' not in out['reveal']['stored']
    assert out['revealCollapsed']['pinned'] is False and out['revealCollapsed']['open'] == 'false'
    assert sorted(out['revealCollapsed']['stored']) == ['pinned', 'ungrouped']
    assert out['revealCollapsed']['expanded'] == '/tmp/pinned'
    assert out['revealCollapseSticks']
    assert out['revealAgain']['pinned'] and out['revealAgain']['open'] == 'true'
    assert 'pinned' not in out['revealAgain']['stored']

    # Preloaded collapse state survives a cold load; a corrupt store is ignored.
    cold_body = _parse_heads_js() + r'''
const g = nodes.grid.innerHTML;
console.log(JSON.stringify({
  heads: parseHeads(g).map(h => [h.kind, h.text, h.open]),
  tiles: ['/tmp/pinned','/tmp/solo','/tmp/root','/tmp/alpha','/tmp/deep','/tmp/beta','/tmp/loose1']
    .filter(k => g.includes('data-key="' + k + '"')),
}));
'''

    def cold(store):
        return _run_template_node(html, cold_body, data, extra_args=(json.dumps(store),), prefix=prefix)

    o = cold({COLLAPSE_KEY: json.dumps([work_sid])})
    assert o['heads'] == [['pinned', 'Pinned', 'true'], ['group', 'Solo', 'true'],
                          ['group', 'Work', 'false'], ['ungrouped', 'Ungrouped', 'true']], o['heads']
    assert o['tiles'] == ['/tmp/pinned', '/tmp/solo', '/tmp/loose1'], o['tiles']
    o = cold({COLLAPSE_KEY: json.dumps([alpha_sid])})
    assert ['group', 'Alpha', 'false'] in o['heads'] and ['group', 'Work', 'true'] in o['heads'], o['heads']
    assert ['group', 'Beta', 'true'] in o['heads'], o['heads']
    assert ['group', 'Deep', 'false'] not in o['heads']  # collapsed parent hides child headings
    assert o['tiles'] == ['/tmp/pinned', '/tmp/solo', '/tmp/root', '/tmp/beta', '/tmp/loose1'], o['tiles']
    o = cold({COLLAPSE_KEY: json.dumps(['pinned'])})
    assert o['heads'][0] == ['pinned', 'Pinned', 'false']
    assert o['tiles'] == ['/tmp/solo', '/tmp/root', '/tmp/alpha', '/tmp/deep', '/tmp/beta', '/tmp/loose1'], o['tiles']
    o = cold({COLLAPSE_KEY: json.dumps(['ungrouped'])})
    assert o['heads'][-1] == ['ungrouped', 'Ungrouped', 'false']
    assert o['tiles'] == ['/tmp/pinned', '/tmp/solo', '/tmp/root', '/tmp/alpha', '/tmp/deep', '/tmp/beta'], o['tiles']
    o = cold({COLLAPSE_KEY: 'not-json'})
    assert len(o['heads']) == 7 and all(h[2] == 'true' for h in o['heads'])
    assert o['tiles'] == ['/tmp/pinned', '/tmp/solo', '/tmp/root', '/tmp/alpha', '/tmp/deep', '/tmp/beta', '/tmp/loose1'], o['tiles']
    for bad in ('{}', 'null', '{"a":1}', '[1, null, {"x": 2}]'):
        o = cold({COLLAPSE_KEY: bad})
        assert len(o['heads']) == 7 and all(h[2] == 'true' for h in o['heads']), (bad, o['heads'])


def test_template_tile_pin_button():
    data = _section_snapshot()
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    body = r'''
const out = {};
const D = JSON.parse(process.argv[1]);
const g = nodes.grid.innerHTML;
out.twCount = (g.match(/<div class="tw">/g) || []).length;
const blockOf = k => g.split('<div class="tw">').slice(1).find(b => b.includes('data-key="' + k + '"')) || '';
const solo = blockOf('/tmp/solo'), pinned = blockOf('/tmp/pinned');
out.soloTile = solo.includes('<button class="tile ');
out.soloPin = solo.includes('<button class="ebtn tpin" type="button" data-name="solo" data-key="/tmp/solo" data-action="pin" disabled');
out.hasLabel = solo.includes('aria-label="Pin solo"') && solo.includes('aria-pressed="false"');
out.pinnedPin = pinned.includes('class="ebtn tpin on"') && pinned.includes('data-action="unpin" disabled')
  && pinned.includes('aria-pressed="true"');
out.noOldMarker = !g.includes('class="pin"');
out.sibling = solo.indexOf('</button>') >= 0 && solo.indexOf('</button>') < solo.indexOf('class="ebtn tpin"');
apiReady = true; editPainted = true; editUnconfirmed = false;
editCfg = {pin: [], group: {}};
let posts = [];
fetchImpl = (url, opts) => { posts.push(JSON.parse(opts.body));
  return Promise.resolve({ok: true, status: 200, json: async () => ({pin: ['solo'], group: {}})}); };
const tpin = {dataset: {name: 'solo', key: '/tmp/solo', action: 'pin'},
  closest: sel => sel === '.ebtn' ? tpin : null};
expanded = null;
for (const fn of grid.__l.click) fn({target: tpin, stopPropagation(){}, preventDefault(){}});
await new Promise(r => setTimeout(r, 5));
out.pinPosted = posts.length === 1 && posts[0].action === 'pin' && posts[0].name === 'solo';
out.didNotExpand = expanded === null;
posts = [];
const unpin = {dataset: {name: 'alpha', key: '/tmp/alpha', action: 'unpin'},
  closest: sel => sel === '.ebtn' ? unpin : null};
for (const fn of grid.__l.click) fn({target: unpin, stopPropagation(){}, preventDefault(){}});
await new Promise(r => setTimeout(r, 5));
out.unpinPosted = posts.length === 1 && posts[0].action === 'unpin' && posts[0].name === 'alpha';
fetchImpl = () => Promise.reject(new Error('no network'));
S = JSON.parse(JSON.stringify(D));
const mkCls = (...n) => { const s = new Set(n);
  return {contains: x => s.has(x), add: x => s.add(x), remove: x => s.delete(x),
    toggle: (x, on) => { if (on) s.add(x); else s.delete(x); }, has: x => s.has(x)}; };
const mkTpin = (name, on) => {
  const el = {dataset: {name, action: on ? 'unpin' : 'pin'}, disabled: false, attrs: {},
    setAttribute(k, v){ el.attrs[k] = v; },
    classList: mkCls('ebtn', 'tpin', ...(on ? ['on'] : []))};
  return el;
};
const a = mkTpin('pinned', false), b = mkTpin('solo', true);
const prevQ = grid.querySelectorAll;
grid.querySelectorAll = sel => sel === '.ebtn' ? [a, b] : [];
lockEditorToPublished();
grid.querySelectorAll = prevQ;
out.lockTpin = a.disabled && b.disabled && a.dataset.action === 'unpin'
  && a.attrs['aria-pressed'] === 'true' && a.classList.contains('on')
  && b.dataset.action === 'pin' && b.attrs['aria-pressed'] === 'false' && !b.classList.contains('on');
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data)
    assert out['twCount'] == 9, out['twCount']
    assert out['soloTile'] and out['soloPin'] and out['hasLabel'] and out['pinnedPin']
    assert out['noOldMarker'] and out['sibling']
    assert out['pinPosted'] and out['didNotExpand'] and out['unpinPosted']
    assert out['lockTpin']


def test_template_group_save_and_picker():
    data = _section_snapshot()
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    body = r'''
const out = {};
const D = JSON.parse(process.argv[1]);
apiReady = true; editPainted = true; editUnconfirmed = false;
editCfg = {pin: [], group: {b1: 'Work/Alpha', b2: 'Work/Alpha/Deep', b3: 'Work/Beta', b4: 'Work', b5: 'Solo'}};
const m0 = buildProjects(D);
const solo = m0.projects.find(p => p.name === 'solo');
const d = detailHtml(solo, m0.projects.map(p => p.group));
out.saveBtn = d.includes('<button class="ebtn gsave" data-name="solo" data-key="/tmp/solo" data-action="group">Save</button>');
out.input = d.includes('<input class="einput" data-name="solo" list="group-picker" placeholder="group…" title="Group name, or Parent/Child for a sub-group" value="">');
out.hint = d.includes('<span class="ehint">sub-groups: type <b>Parent/Child</b></span>');
out.picker = d.includes('<datalist id="group-picker">');
out.options = d.match(/<option value="[^"]*"><\/option>/g) || [];
const d2 = detailHtml(solo, ['A & "B"', 'X/Y']);
out.escOpts = d2.includes('<option value="A &amp; &quot;B&quot;"></option>')
  && d2.includes('<option value="X/Y"></option>') && d2.includes('<option value="X"></option>');
out.noChangeListener = !(grid.__l.change || []).length;
let posts = [];
fetchImpl = (url, opts) => { posts.push(JSON.parse(opts.body));
  return Promise.resolve({ok: true, status: 200, json: async () => ({pin: [], group: {solo: 'Work/Docs'}})}); };
const inp = {dataset: {name: 'solo'}, value: '  Work/Docs  '};
const prevQ = grid.querySelectorAll;
grid.querySelectorAll = sel => sel === '.einput' ? [inp] : [];
const sbtn = {dataset: {name: 'solo', key: '/tmp/solo', action: 'group'},
  closest: sel => sel === '.ebtn' ? sbtn : null};
for (const fn of grid.__l.click) fn({target: sbtn, stopPropagation(){}, preventDefault(){}});
await new Promise(r => setTimeout(r, 5));
out.savePosted = posts.length === 1 && posts[0].action === 'group' && posts[0].name === 'solo'
  && posts[0].value === 'Work/Docs';
grid.querySelectorAll = prevQ;
posts = [];
const inp2 = {dataset: {name: 'solo'}, value: ' Team/Sub ',
  closest: sel => sel === '.einput' ? inp2 : null};
// typing / Enter / change without pressing Save never posts (datalist keeps its own Enter)
let prevented = false;
for (const fn of (grid.__l.keydown || [])) fn({key: 'Enter', target: inp2, preventDefault(){ prevented = true; }});
if ((grid.__l.change || []).length) for (const fn of grid.__l.change) fn({target: inp2});
await new Promise(r => setTimeout(r, 5));
out.changeSilent = !prevented && posts.length === 0;
apiReady = false; editPainted = false;
grid.querySelectorAll = sel => sel === '.einput' ? [inp] : [];
for (const fn of grid.__l.click) fn({target: sbtn, stopPropagation(){}, preventDefault(){}});
grid.querySelectorAll = prevQ;
await new Promise(r => setTimeout(r, 5));
out.guarded = posts.length === 0;
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data)
    assert out['saveBtn'] and out['input'] and out['picker'] and out['hint'], out
    opts = [o.split('"')[1] for o in out['options']]
    assert opts == ['Solo', 'Work', 'Work/Alpha', 'Work/Alpha/Deep', 'Work/Beta'], opts
    assert out['escOpts']
    assert out['noChangeListener']
    assert out['savePosted']
    assert out['changeSilent'] and out['guarded'], out


def test_template_tpin_handoff_and_focus():
    data = _section_snapshot()
    todo = {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
            'first_open': None, 'items_truncated': False, 'items': []}
    data['projects'].append({'name': 'scratchy', 'path': '/private/tmp/scratchy', 'running': 0,
                             'last_at': None, 'hermes_total': 0, 'codex_total': 0,
                             'todo': dict(todo), 'hermes': [], 'codex': [], 'pin': 0})
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    body = r'''
const out = {};
const D = JSON.parse(process.argv[1]);
const mkCls = (...n) => { const s = new Set(n);
  return {contains: x => s.has(x), add: x => s.add(x), remove: x => s.delete(x),
    toggle: (x, on) => { if (on) s.add(x); else s.delete(x); }, has: x => s.has(x)}; };
apiReady = true; editUnconfirmed = false; editPainted = true;
editCfg = {pin: ['scratchy'], group: {}};
S = JSON.parse(JSON.stringify(D));
expanded = '/private/tmp/scratchy';
render();
const prev = model;
editCfg = {pin: [], group: {}};
const next = buildProjects(S);
reconcileExpanded(next, {cls: 'tpin', key: '/private/tmp/scratchy', name: 'scratchy'},
  {action: 'unpin', key: '/private/tmp/scratchy', epoch: viewEpoch}, prev);
out.handoffMoved = expanded === SCRATCH_KEY && !!handoff && handoff.tile === SCRATCH_KEY
  && foldedRevealKey === '/private/tmp/scratchy';
expanded = null; handoff = null; viewChanged();
// a repaint refocuses the detail Pin button, never the tile pin sibling listed before it
const tpinA = {tagName: 'BUTTON', classList: mkCls('ebtn', 'tpin'), disabled: false,
  dataset: {name: 'alpha', key: '/tmp/alpha', action: 'unpin'}, focus(){ tpinA.focused = true; }};
const detA = {tagName: 'BUTTON', classList: mkCls('ebtn'), disabled: false,
  dataset: {name: 'alpha', key: '/tmp/alpha', action: 'unpin'}, focus(){ detA.focused = true; }};
const prevQ = grid.querySelectorAll;
grid.querySelectorAll = sel => sel === '.ebtn' ? [tpinA, detA] : [];
restoreFocus({cls: 'ebtn', name: 'alpha', key: '/tmp/alpha'});
out.focusSkipsTpin = !tpinA.focused && detA.focused === true;
// a tpin focus key falls back to the matching detail button when no tile tpin is mounted
tpinA.focused = false; detA.focused = false;
grid.querySelectorAll = sel => sel === '.tpin' ? [] : sel === '.ebtn' ? [tpinA, detA] : [];
restoreFocus({cls: 'tpin', key: '/tmp/alpha'});
out.focusTpinFallback = !tpinA.focused && detA.focused === true;
// the Save button keeps its own focus identity (never collapses onto the detail Pin button)
const gsaveA = {tagName: 'BUTTON', classList: mkCls('ebtn', 'gsave'), disabled: false,
  dataset: {name: 'alpha', key: '/tmp/alpha', action: 'group'}, focus(){ gsaveA.focused = true; }};
out.gsaveKey = focusKey(gsaveA).cls === 'gsave';
tpinA.focused = false; detA.focused = false; gsaveA.focused = false;
grid.querySelectorAll = sel => sel === '.gsave' ? [gsaveA] : [];
restoreFocus(focusKey(gsaveA));
out.gsaveRestores = gsaveA.focused === true && !detA.focused && !tpinA.focused;
// an ebtn focus key never lands on the Save button when the Pin button is missing
gsaveA.focused = false;
grid.querySelectorAll = sel => sel === '.ebtn' ? [tpinA, gsaveA] : [];
restoreFocus({cls: 'ebtn', name: 'alpha', key: '/tmp/alpha'});
out.ebtnSkipsSave = !gsaveA.focused && !tpinA.focused;
// a disabled tile tpin must not swallow the fallback to the mounted detail button
tpinA.disabled = true; tpinA.focused = false; detA.focused = false;
grid.querySelectorAll = sel => sel === '.tpin' ? [tpinA] : sel === '.ebtn' ? [tpinA, detA] : [];
restoreFocus({cls: 'tpin', key: '/tmp/alpha'});
out.disabledTpinFallback = !tpinA.focused && detA.focused === true;
grid.querySelectorAll = prevQ;
console.log(JSON.stringify(out));
'''
    out = _run_template_node(html, body, data)
    assert out['handoffMoved'], out
    assert out['focusSkipsTpin'], out
    assert out['focusTpinFallback'], out
    assert out['gsaveKey'] and out['gsaveRestores'] and out['ebtnSkipsSave'], out
    assert out['disabledTpinFallback'], out


def test_template_native_poll_preserves_view():
    chrome = _require_chrome_node()
    items = [{'done': False, 'text': f'open todo {i}'} for i in range(16)]
    sessions = [{'id': f'h{i}', 'harness': 'hermes', 'profile': 'default', 'source': 'chat',
                 'title': f'titled session {i}', 'path': '/tmp/alpha',
                 'last_at': '2026-01-02T03:00:00+00:00', 'state': 'closed',
                 'message_count': 2, 'model': 'm'} for i in range(6)]
    def proj(name, group, todo=None, hermes=()):
        p = {'name': name, 'path': '/tmp/' + name, 'running': 0,
             'last_at': '2026-01-02T03:00:00+00:00', 'hermes_total': len(hermes),
             'codex_total': 0, 'hermes': list(hermes), 'codex': [], 'group': group}
        p['todo'] = todo or {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
                             'first_open': None, 'items_truncated': False, 'items': []}
        return p
    alpha = proj('alpha', 'Work', {'file': '/tmp/alpha/docs/TODO.md', 'done': 0, 'open': 16,
               'total': 16, 'pct': 0, 'first_open': 'open todo 0', 'items_truncated': False,
               'items': items}, sessions)
    v1 = {'generated_at': '2026-01-02T03:04:05+00:00', 'window_days': 7, 'errors': [],
          'totals': {'projects': 3, 'hermes_sessions': 7, 'codex_sessions': 0, 'running': 0,
                     'todo_done': 0, 'todo_total': 16},
          'projects': [alpha, proj('beta', 'Work', hermes=sessions[:1]), proj('gamma', 'Solo')]}
    v2 = json.loads(json.dumps(v1))
    v2['generated_at'] = '2026-01-02T03:04:06+00:00'
    v2['totals']['projects'] = 4
    v2['projects'].append(proj('delta', 'Work'))
    data = v1
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    js = r'''
    const assert = require('node:assert/strict'), html = require('node:fs').readFileSync(0);
    let flipped = false;
    const v1 = process.argv[3], v2 = process.argv[4];
    const server = require('node:http').createServer((req, res) => {
      res.setHeader('Connection', 'close');
      if (req.url === '/flip'){ flipped = true; return res.writeHead(200).end('ok'); }
      if (req.url === '/') return res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}).end(html);
      if (req.url === '/status.json') return res.writeHead(200, {'Content-Type':'application/json'}).end(flipped ? v2 : v1);
      if (req.url === '/api/overrides') return res.writeHead(200, {'Content-Type':'application/json'})
        .end('{"pin":[],"group":{"alpha":"Work","beta":"Work","gamma":"Solo"}}');
      res.writeHead(404).end();
    });
    server.listen(0, '127.0.0.1', async () => {
      const chrome = require('node:child_process').spawn(process.argv[1], [
        '--headless', '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
        '--user-data-dir=' + process.argv[2], '--remote-debugging-pipe', '--window-size=1200,700',
        'about:blank'], {stdio:['ignore','ignore','ignore','pipe','pipe']});
      const timer = setTimeout(() => { console.error('CDP timeout'); process.exitCode = 1; chrome.kill(); server.close(); }, 15000);
      let id = 0, buffer = '', sessionId;
      const pending = new Map(), pageExceptions = [];
      chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
        const messages = (buffer + chunk).split('\0'); buffer = messages.pop();
        for (const msg of messages){
          const m = JSON.parse(msg);
          if (m.method === 'Runtime.exceptionThrown'){
            const d = m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text;
            pageExceptions.push(d); console.error(d);
          }
          if (m.id) { pending.get(m.id)(m); pending.delete(m.id); }
        }
      });
      async function call(method, params = {}){
        const reply = new Promise(resolve => pending.set(++id, resolve));
        chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
        const m = await reply; assert.ifError(m.error); return m.result;
      }
      async function evaluate(expression){
        const r = await call('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true});
        assert.ifError(r.exceptionDetails); return r.result.value;
      }
      async function clickExpr(expr){
        const p = await evaluate(`(() => { const el = ${expr}; if (!el) return null; el.scrollIntoView({block:'center'}); const r = el.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2}; })()`);
        assert.ok(p, 'no element for ' + expr);
        for (const type of ['mousePressed', 'mouseReleased'])
          await call('Input.dispatchMouseEvent', {type, x:p.x, y:p.y, button:'left', clickCount:1});
      }
      async function waitFor(cond, what, timeout = 5000, interval = 25){
        const t0 = Date.now();
        for (;;){
          if (await evaluate(cond)) return true;
          if (Date.now() - t0 >= timeout)
            throw new Error('timed out after ' + timeout + 'ms waiting for ' + what);
          await new Promise(r => setTimeout(r, interval));
        }
      }
      try {
        const pages = (await call('Target.getTargets')).targetInfos.filter(t => t.type === 'page');
        sessionId = (await call('Target.attachToTarget', {targetId: pages[0].targetId, flatten:true})).sessionId;
        await call('Runtime.enable');
        await call('Page.navigate', {url: 'http://127.0.0.1:' + server.address().port + '/'});
        while (!await evaluate('typeof apiReady !== "undefined" && apiReady && !resyncBusy && !!S && canEdit()'))
          await new Promise(r => setTimeout(r, 25));
        await clickExpr(`document.querySelector('.ghead[data-kind="group"][data-group="Solo"]')`);
        await waitFor(`document.querySelector('.ghead[data-kind="group"][data-group="Solo"]')?.getAttribute('aria-expanded') === 'false'`,
          'Solo section to collapse');
        await clickExpr(`document.querySelector('.tw .tile[data-key="/tmp/alpha"]')`);
        await waitFor(`expanded === '/tmp/alpha' && !!document.querySelector('.detail[role="region"] .todo-list')`,
          'alpha detail and its todo list to render');
        await clickExpr('document.querySelector(".detail details[data-fold] summary")');
        await waitFor(`document.querySelector('.detail details[data-fold]')?.open === true`,
          'session fold to open');
        await clickExpr('document.getElementById("q")');
        await call('Input.insertText', {text: 'al'});
        await waitFor(`document.getElementById('q').value === 'al' && document.getElementById('count').textContent === '1 of 3 projects'`,
          'search "al" to filter the grid to alpha');
        await evaluate('(() => { window.__todoMarker = document.querySelector(".detail .todo-list"); return 1; })()');
        await evaluate('(() => { const sel = document.getElementById("listFilter"); sel.value = "open"; sel.dispatchEvent(new Event("change")); return 1; })()');
        await waitFor('!window.__todoMarker.isConnected',
          'list-filter change to re-render the grid');
        const before = await evaluate(`(() => {
          const tl = document.querySelector('.detail .todo-list');
          tl.scrollTop = 60;
          window.scrollTo(0, 140);
          const fold = document.querySelector('.detail details[data-fold]');
          return {expanded, y: window.scrollY, fold: fold ? fold.open : null,
                  todoTop: tl.scrollTop, q: document.getElementById('q').value,
                  lf: document.getElementById('listFilter').value,
                  count: document.getElementById('count').textContent,
                  gen: S.generated_at,
                  collapsed: JSON.parse(window.localStorage.getItem(COLLAPSE_KEY) || '[]')};
        })()`);
        assert.equal(before.expanded, '/tmp/alpha');
        assert.equal(before.fold, true, 'session fold should be open before poll');
        assert.ok(before.y > 0, 'page should be scrolled: ' + before.y);
        assert.ok(before.todoTop > 0, 'todo list should be scrolled: ' + before.todoTop);
        assert.ok(before.collapsed.includes('group:' + [...'Solo'].map(c => c.charCodeAt(0).toString(16)).join('-')),
          'Solo section collapse should be persisted: ' + JSON.stringify(before.collapsed));
        assert.equal(before.count, '1 of 3 projects', before.count);
        await evaluate('(() => { window.__to = []; const origTo = window.scrollTo;'
          + ' const origScroll = window.scroll;'
          + ' window.scrollTo = function(...a){ window.__to.push(a); return origTo.apply(window, a); };'
          + ' window.scroll = function(...a){ window.__to.push(a); return origScroll.apply(window, a); };'
          + ' return 1; })()');
        await evaluate('fetch("/flip").then(r => r.status)');
        await evaluate('poll()');
        const after = await evaluate(`(() => {
          const tl = document.querySelector('.detail .todo-list');
          const fold = document.querySelector('.detail details[data-fold]');
          return {expanded, y: window.scrollY, fold: fold ? fold.open : null,
                  todoTop: tl ? tl.scrollTop : null, q: document.getElementById('q').value,
                  lf: document.getElementById('listFilter').value,
                  count: document.getElementById('count').textContent,
                  detail: !!document.querySelector('.detail[role="region"]'),
                  gen: S.generated_at, hasDelta: model.projects.some(p => p.name === 'delta'),
                  collapsed: JSON.parse(window.localStorage.getItem(COLLAPSE_KEY) || '[]'),
                  to: window.__to,
                  deltaTile: !!document.querySelector('.tw .tile[data-key="/tmp/delta"]')};
        })()`);
        assert.equal(after.gen, '2026-01-02T03:04:06+00:00', 'poll must have painted the new snapshot');
        assert.equal(after.expanded, '/tmp/alpha');
        assert.equal(after.detail, true);
        assert.equal(after.fold, true, 'open <details> fold must survive the poll repaint');
        assert.equal(after.todoTop, before.todoTop, 'todo-list scrollTop must survive');
        assert.equal(after.y, before.y, 'window scroll must survive');
        const restoreY = a => {
          let v = a;
          if (Array.isArray(v) && v.length === 1) v = v[0];
          if (Array.isArray(v)) return (v[0] === 0 || v[0] === null || v[0] === undefined)
            && typeof v[1] === 'number' ? v[1] : null;
          if (v && typeof v === 'object') return typeof v.top === 'number' ? v.top
            : (typeof v.y === 'number' ? v.y : null);
          return typeof v === 'number' ? v : null;
        };
        assert.deepEqual([[0, 140], [140], [{top: 140, left: 0}], [{y: 140}], [null, 140], [], [10, undefined]].map(restoreY),
          [140, 140, 140, 140, 140, null, null],
          'restoreY accepts positional, single-arg and options-object scroll calls; non-restores -> null');
        assert.ok(after.to.some(a => restoreY(a) === before.y),
          'applyStatus must restore window scroll to y=' + before.y + ': ' + JSON.stringify(after.to));
        assert.equal(after.q, 'al');
        assert.equal(after.lf, 'open');
        assert.equal(after.count, '1 of 4 projects', after.count);
        assert.deepEqual(after.collapsed, before.collapsed, 'collapsed section state survives the poll');
        assert.equal(after.hasDelta, true);
        assert.equal(after.deltaTile, false, 'search filter still hides the new unrelated project');
        await evaluate('(() => { const q = document.getElementById("q"); q.value = ""; q.dispatchEvent(new Event("input"));'
          + ' const sel = document.getElementById("listFilter"); sel.value = "all"; sel.dispatchEvent(new Event("change")); return 1; })()');
        const cleared = await evaluate(`({delta: !!document.querySelector('.tw .tile[data-key="/tmp/delta"]'),
          solo: document.querySelector('.ghead[data-kind="group"][data-group="Solo"]').getAttribute('aria-expanded')})`);
        assert.equal(cleared.delta, true, 'clearing the search shows the new project');
        assert.equal(cleared.solo, 'false', 'the collapsed Solo section is still collapsed');
        const spyCount = await evaluate('window.__to.length');
        await evaluate('window.scroll(0, 3); 1');
        const spyAfter = await evaluate('window.__to');
        assert.ok(spyAfter.length === spyCount + 1 && restoreY(spyAfter[spyAfter.length - 1]) === 3,
          'window.scroll spy records calls too: ' + JSON.stringify(spyAfter));
        assert.equal(pageExceptions.length, 0, 'page exceptions: ' + pageExceptions.join(' | '));
        sessionId = undefined;
        assert.deepEqual((await (await call('Target.getTargets')).targetInfos).filter(t => t.type === 'page').map(t => t.targetId), [pages[0].targetId]);
      } catch (e) { console.error(e); process.exitCode = 1; }
      finally {
        clearTimeout(timer); server.close();
        await new Promise(res => { let done = false; const finish = () => { if (!done){ done = true; res(); } };
          chrome.once('exit', finish); chrome.kill(); setTimeout(finish, 500); });
      }
    });'''
    with tempfile.TemporaryDirectory(prefix='dashboard-poll-') as profile:
        subprocess.run(['node', '-e', js, chrome, profile, json.dumps(v1), json.dumps(v2)],
                       input=html, text=True, check=True, timeout=25)


def test_template_section_heading_fill_style():
    css = TEMPLATE.read_text(encoding='utf-8')
    ghead = css.split('.ghead{', 1)[1].split('}', 1)[0]
    # section headings are filled bars, not bare text
    assert 'background:var(--card)' in ghead, ghead
    assert 'border:1px solid var(--line)' in ghead, ghead
    assert 'border-radius:9px' in ghead, ghead
    assert '.ghead:hover{' in css
    hover = css.split('.ghead:hover{', 1)[1].split('}', 1)[0]
    assert 'background:var(--card-h)' in hover, hover
    ungrouped = css.split('.ghead[data-kind="ungrouped"]{', 1)[1].split('}', 1)[0]
    assert 'border-top' not in ungrouped, ungrouped


def test_template_native_subgroup_indent_layout():
    chrome = _require_chrome_node()
    todo = {'file': None, 'done': 0, 'open': 0, 'total': 0, 'pct': None,
            'first_open': None, 'items_truncated': False, 'items': []}

    def proj(name, group, **extra):
        p = {'name': name, 'path': '/tmp/' + name, 'running': 0, 'last_at': None,
             'hermes_total': 0, 'codex_total': 0, 'todo': dict(todo),
             'hermes': [], 'codex': [], 'group': group}
        p.update(extra)
        return p

    list_todo = {'file': '/tmp/southjerseyreal.estate/docs/TODO.md', 'done': 3, 'open': 5,
                 'total': 8, 'pct': 38, 'first_open': 'open item', 'items_truncated': False,
                 'items': [{'done': False, 'text': 'open item'}]}
    projects = ([proj('pe1', 'Real Estate'), proj('pe2', 'Real Estate'),
                 proj('pe3', 'Real Estate'), proj('pre', 'Real Estate/PreconstructionPlanning')]
                + [proj('sj1', 'Real Estate/SJRE'), proj('sj2', 'Real Estate/SJRE'),
                   proj('sj3', 'Real Estate/SJRE'),
                   proj('southjerseyreal.estate', 'Real Estate/SJRE',
                        last_at='2026-01-01T00:00:00Z', todo=dict(list_todo))])
    data = {'generated_at': '2026-01-02T03:04:05+00:00', 'window_days': 7, 'errors': [],
            'totals': {'projects': 8, 'hermes_sessions': 0, 'codex_sessions': 0,
                       'running': 0, 'todo_done': 0, 'todo_total': 0},
            'projects': projects}
    html = collect.render_html(data, TEMPLATE.read_text(encoding='utf-8'))
    js = r'''
    const assert = require('node:assert/strict'), html = require('node:fs').readFileSync(0);
    const server = require('node:http').createServer((req, res) => {
      res.setHeader('Connection', 'close');
      if (req.url === '/') return res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}).end(html);
      res.writeHead(404).end();
    });
    server.listen(0, '127.0.0.1', async () => {
      const chrome = require('node:child_process').spawn(process.argv[1], [
        '--headless', '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
        '--user-data-dir=' + process.argv[2], '--remote-debugging-pipe', '--window-size=1200,900',
        'about:blank'], {stdio:['ignore','ignore','ignore','pipe','pipe']});
      const timer = setTimeout(() => {
        console.error('CDP timeout');
        process.exitCode = 1;
        chrome.kill();
        server.close();
      }, 10000);
      let id = 0, buffer = '', sessionId;
      const pending = new Map();
      chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
        const messages = (buffer + chunk).split('\0');
        buffer = messages.pop();
        for (const msg of messages){
          const m = JSON.parse(msg);
          if (m.id) { pending.get(m.id)(m); pending.delete(m.id); }
        }
      });
      async function call(method, params = {}){
        const reply = new Promise(resolve => pending.set(++id, resolve));
        chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
        const m = await reply;
        assert.ifError(m.error);
        return m.result;
      }
      async function evaluate(expression){
        const r = await call('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true});
        assert.ifError(r.exceptionDetails);
        return r.result.value;
      }
      try {
        const tabs = async () => (await call('Target.getTargets')).targetInfos.filter(t => t.type === 'page');
        const pages = await tabs();
        assert.equal(pages.length, 1);
        sessionId = (await call('Target.attachToTarget', {targetId:pages[0].targetId, flatten:true})).sessionId;
        await call('Runtime.enable');
        await call('Page.navigate', {url:'http://127.0.0.1:' + server.address().port + '/'});
        const ready = `document.querySelectorAll('.ghead').length >= 2`;
        for (let i = 0; i < 200 && !await evaluate(ready); i++)
          await new Promise(resolve => setTimeout(resolve, 25));
        assert.equal(await evaluate(ready), true);
        const geo = await evaluate(`(() => {
          const grid = document.getElementById('grid');
          const gs = getComputedStyle(grid);
          const cols = gs.gridTemplateColumns.split(' ').map(parseFloat);
          const gr = grid.getBoundingClientRect();
          const rect = e => { const r = e.getBoundingClientRect(); return {x:r.x, w:r.width}; };
          const head = g => rect(document.querySelector('.ghead[data-group="' + g + '"]'));
          const tile = k => rect(document.querySelector('.tile[data-key="' + k + '"]'));
          const hs = getComputedStyle(document.querySelector('.ghead[data-group="Real Estate"]'));
          const sgrp = document.querySelector('.ghead[data-group="Real Estate/SJRE"]').parentElement;
          return {col: cols[0], gap: parseFloat(gs.rowGap) || 10, grid: {x: gr.x, w: gr.width},
            parentHead: head('Real Estate'), subHead: head('Real Estate/SJRE'),
            parentTile: tile('/tmp/pe1'), subTile: rect(sgrp.querySelector('.tile')),
            bg: hs.backgroundColor, radius: hs.borderTopLeftRadius};
        })()`);
        const step = geo.col + geo.gap;
        assert.ok(Math.abs(geo.subHead.x - (geo.parentHead.x + step)) < 0.6, JSON.stringify(geo));
        assert.ok(Math.abs(geo.subTile.x - (geo.parentTile.x + step)) < 0.6, JSON.stringify(geo));
        assert.ok(Math.abs(geo.subTile.w - geo.parentTile.w) < 0.6, JSON.stringify(geo));
        assert.ok(Math.abs(geo.subHead.w - (geo.parentHead.w - step)) < 0.6, JSON.stringify(geo));
        assert.equal(geo.parentHead.x, geo.grid.x);
        assert.equal(geo.parentHead.w, geo.grid.w);
        assert.equal(geo.bg, 'rgb(19, 23, 31)');
        assert.equal(geo.radius, '9px');
        await call('Emulation.setDeviceMetricsOverride',
                   {width:320, height:900, deviceScaleFactor:1, mobile:false});
        await new Promise(resolve => setTimeout(resolve, 80));
        const narrow = await evaluate(`(() => {
          const sub = document.querySelector('.ghead[data-group="Real Estate/SJRE"]').getBoundingClientRect();
          const par = document.querySelector('.ghead[data-group="Real Estate"]').getBoundingClientRect();
          const long = document.querySelector('.ghead[data-group="Real Estate/PreconstructionPlanning"]').getBoundingClientRect();
          const grow = document.getElementById('grid').getBoundingClientRect();
          return {sw: document.documentElement.scrollWidth, iw: innerWidth,
                  subx: sub.x, parx: par.x, subw: sub.width,
                  longRight: long.right, gridRight: grow.right, longWidth: long.width};
        })()`);
        assert.ok(narrow.sw <= narrow.iw + 1, JSON.stringify(narrow));
        assert.ok(narrow.subx > narrow.parx, JSON.stringify(narrow));
        assert.ok(narrow.longRight <= narrow.gridRight + 0.6, JSON.stringify(narrow));
        const detail = await evaluate(`(async () => {
          document.querySelector('.tile[data-key="/tmp/sj1"]').click();
          await new Promise(r => setTimeout(r, 40));
          const d = document.querySelector('.detail');
          const inp = document.querySelector('.detail .einput');
          const dr = d.getBoundingClientRect();
          const ir = inp ? inp.getBoundingClientRect() : null;
          const res = {sw: document.documentElement.scrollWidth, iw: innerWidth,
                       detailWidth: dr.width, inputRight: ir ? ir.right : null,
                       detailRight: dr.right};
          document.querySelector('.tile[data-key="/tmp/sj1"]').click();
          await new Promise(r => setTimeout(r, 40));
          return res;
        })()`);
        assert.ok(detail.sw <= detail.iw + 1, JSON.stringify(detail));
        assert.ok(detail.inputRight === null || detail.inputRight <= detail.detailRight + 0.6,
                  JSON.stringify(detail));
        const longDetail = await evaluate(`(async () => {
          document.querySelector('.tile[data-key="/tmp/southjerseyreal.estate"]').click();
          await new Promise(r => setTimeout(r, 40));
          const d = document.querySelector('.detail');
          const dr = d.getBoundingClientRect();
          const extending = [...d.querySelectorAll('*')]
            .filter(e => e.getBoundingClientRect().right > dr.right + 0.6)
            .map(e => e.className || e.tagName);
          const rects = el => { const g = document.createRange(); g.selectNodeContents(el);
            return [...g.getClientRects()].map(r => [r.left, r.right, r.top, r.bottom]); };
          const nameRects = rects(d.querySelector('.cname'));
          const pctRects = rects(d.querySelector('.cpct'));
          const overlap = nameRects.some(a => pctRects.some(b =>
            a[1] > b[0] + 1 && a[0] < b[1] - 1 && a[3] > b[2] + 1 && a[2] < b[3] - 1));
          const res = {sw: document.documentElement.scrollWidth, iw: innerWidth,
                       extending: extending.slice(0, 6), overlap: overlap,
                       nameLines: nameRects.length};
          document.querySelector('.tile[data-key="/tmp/southjerseyreal.estate"]').click();
          await new Promise(r => setTimeout(r, 40));
          return res;
        })()`);
        assert.ok(longDetail.sw <= longDetail.iw + 1, JSON.stringify(longDetail));
        assert.deepEqual(longDetail.extending, [], JSON.stringify(longDetail));
        assert.equal(longDetail.overlap, false, JSON.stringify(longDetail));
        await call('Emulation.setDeviceMetricsOverride',
                   {width:280, height:900, deviceScaleFactor:1, mobile:false});
        await new Promise(resolve => setTimeout(resolve, 80));
        const one = await evaluate(`(() => {
          const g = getComputedStyle(document.getElementById('grid'));
          const sub = document.querySelector('.ghead[data-group="Real Estate/SJRE"]').getBoundingClientRect();
          const par = document.querySelector('.ghead[data-group="Real Estate"]').getBoundingClientRect();
          return {cols: g.gridTemplateColumns.split(' ').length,
                  sw: document.documentElement.scrollWidth, iw: innerWidth,
                  subx: sub.x, parx: par.x};
        })()`);
        assert.equal(one.cols, 1, JSON.stringify(one));
        assert.ok(one.sw <= one.iw + 1, JSON.stringify(one));
        assert.ok(Math.abs(one.subx - one.parx) < 0.6, JSON.stringify(one));
        sessionId = undefined;
        assert.deepEqual((await tabs()).map(t => t.targetId), [pages[0].targetId]);
      } catch (e) { console.error(e); process.exitCode = 1; }
      finally {
        clearTimeout(timer);
        server.close();
        chrome.kill();
      }
    });'''
    with tempfile.TemporaryDirectory(prefix='dashboard-indent-') as profile:
        subprocess.run(['node', '-e', js, chrome, profile], input=html, text=True,
                       check=True, timeout=20)


if __name__ == '__main__':
    suite = unittest.TestSuite(unittest.FunctionTestCase(f) for n, f in globals().items()
                               if n.startswith('test_') and callable(f))
    sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
