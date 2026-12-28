#!/usr/bin/env python3
"""Container entrypoint.

- installs shutdown handlers before any startup work
- validates the writable dirs like collect.py does before creating anything
- installs template.html atomically (unique staging file + os.replace)
- requires a successful first collection before serving anything
- supervises all children: forwards TERM/INT to them, reaps them, and exits
  non-zero if the watcher or the server dies unexpectedly
"""
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import collect  # noqa: E402

TEMPLATE = HERE / 'template.html'
COLLECTOR = HERE / 'collect.py'

# The HTTP child waits for one byte on stdin before binding, then pauses briefly
# so a shutdown that arrives just after the go byte still kills it before it binds.
SERVER_BOOTSTRAP = (
    "import os, runpy, sys, time\n"
    "if os.read(0, 1) != b'1':\n"
    "    sys.exit(1)\n"
    "time.sleep(0.1)\n"
    "port, out = sys.argv[1], sys.argv[2]\n"
    "sys.argv = ['http.server', port, '--bind', '0.0.0.0', '--directory', out]\n"
    "runpy.run_module('http.server', run_name='__main__')\n"
)


def fail(msg: str):
    print(msg, file=sys.stderr)
    sys.exit(1)


def _reset_child_signals():
    """Run in the forked child before exec: spawn() blocks TERM/INT in the parent
    across the launch window, so the child must start with them unblocked."""
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM, signal.SIGINT})


def resolve_writable(name: str) -> pathlib.Path:
    raw = os.environ.get(name) or ''
    target = pathlib.Path(raw).expanduser()
    if not raw or not target.is_absolute():
        fail(f'Refusing {name}={raw!r}: must be an absolute path')
    target = target.resolve()
    for root in (collect.HERMES_HOME, collect.CODEX_HOME):
        r = root.expanduser().resolve()
        if target == r or r in target.parents:
            fail(f'Refusing protected {name}={target}')
    probe = target
    while not probe.exists():
        probe = probe.parent
    try:
        protected = collect._protected(probe)
    except OSError:
        protected = True
    if protected:
        fail(f'Refusing protected {name}={target}')
    return target


def install_template(out: pathlib.Path):
    data = TEMPLATE.read_bytes()
    fd, tmp = tempfile.mkstemp(prefix='.template.', dir=out)  # O_EXCL, never follows a link
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
        os.replace(tmp, out / 'template.html')  # replaces a symlink/hard link itself
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main() -> int:
    children = []
    shutting_down = False
    cache = None

    def handle(signum, _frame):
        nonlocal shutting_down
        shutting_down = True
        for proc in children:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

    # Shutdown handling goes in before any startup work: a TERM during the
    # first collection must stop the process instead of being ignored.
    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)

    def spawn(cmd, stdin=None):
        # Block shutdown signals across the launch+registration window so a TERM
        # that arrives now is handled only after the new child is in `children`.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
        try:
            if shutting_down:
                return None
            env = dict(os.environ)
            if cache is not None:
                # Hand the collectors the validated cache path, never the original spelling.
                env['AGENT_DASHBOARD_CACHE_DIR'] = str(cache)
            proc = subprocess.Popen(cmd, env=env, stdin=stdin, preexec_fn=_reset_child_signals)
            children.append(proc)
            return proc
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM, signal.SIGINT})
            # Let any TERM/INT that arrived while blocked run its handler before
            # the caller inspects shutting_down (a pending signal runs during sleep).
            time.sleep(0.001)

    def reap():
        for proc in children:
            if proc.poll() is None:
                proc.terminate()
        for proc in children:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    out = resolve_writable('OUT_DIR')
    cache = resolve_writable('AGENT_DASHBOARD_CACHE_DIR')
    if shutting_down:
        return 0
    for d in (out, cache):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
    install_template(out)
    if shutting_down:
        return 0

    days = os.environ.get('DAYS', '7')
    interval = os.environ.get('INTERVAL', '15')
    port = os.environ.get('PORT', '8787')

    # A successful first collection is required before anything is served.
    first = spawn([sys.executable, str(COLLECTOR), '--days', days, '--out-dir', str(out)])
    if first is None:
        return 0
    while first.poll() is None and not shutting_down:
        try:
            first.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
    if shutting_down:
        reap()
        return 0
    if first.returncode != 0:
        reap()
        return first.returncode or 1

    # Gate the HTTP child on an explicit "go" byte written only after the child
    # is registered and startup was not cancelled.
    read_fd, write_fd = os.pipe()
    server = spawn([sys.executable, '-c', SERVER_BOOTSTRAP, port, str(out)], stdin=read_fd)
    os.close(read_fd)
    if server is None or shutting_down:
        os.close(write_fd)
        reap()
        return 0
    epipe = False
    try:
        os.write(write_fd, b'1')
    except BrokenPipeError:
        epipe = True
    os.close(write_fd)
    # Give a shutdown that arrived right around the go byte time to run its
    # handler; the child is in its grace pause and can still be revoked.
    time.sleep(0.001)
    if shutting_down:
        reap()
        return 0
    if epipe:
        reap()
        return 1
    watcher = spawn([sys.executable, str(COLLECTOR), '--watch', '--days', days,
                     '--interval', interval, '--out-dir', str(out)])
    if watcher is None or shutting_down:
        reap()
        return 0

    # Reap all children; stop everything on the first unexpected exit.
    failure = None
    while True:
        if shutting_down:
            break
        if watcher.poll() is not None:
            failure = watcher.returncode or 1
            break
        if server.poll() is not None:
            failure = server.returncode or 1
            break
        try:
            watcher.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass

    reap()
    if shutting_down:
        return 0
    return failure or 1


if __name__ == '__main__':
    sys.exit(main())
