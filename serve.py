#!/usr/bin/env python3
"""Static dashboard server plus a tiny overrides API (pin + group only).

GET  /api/overrides  -> {"pin": [...], "group": {...}}
POST /api/overrides  -> {"action": "pin"|"unpin"|"group", "name": ..., "value": ...}
Other paths are served read-only from --data.
"""
import argparse
import json
import os
import stat
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

MAX_BYTES = 64 * 1024
MAX_ITEMS = 500
MAX_LEN = 200
_LOCK = threading.Lock()


def _utf8_ok(*vals):
    for v in vals:
        try:
            v.encode('utf-8')
        except UnicodeEncodeError:
            return False
    return True


def apply_action(cfg, body):
    """Field-level mutation: {"action": pin|unpin|group, "name": n, "value": optional}."""
    act = body.get('action') if isinstance(body, dict) else None
    name = body.get('name') if isinstance(body, dict) else None
    if act not in ('pin', 'unpin', 'group'):
        return None, 'unknown action'
    if not isinstance(name, str) or not name or len(name) > MAX_LEN or not _utf8_ok(name):
        return None, 'invalid name'
    out = {'pin': list(cfg.get('pin', [])), 'group': dict(cfg.get('group', {}))}
    if act == 'pin':
        # At the cap, only re-pinning an already pinned name is allowed; never evict.
        if name not in out['pin'] and len(out['pin']) >= MAX_ITEMS:
            return None, 'pin limit reached'
        out['pin'] = [x for x in out['pin'] if x != name] + [name]
    elif act == 'unpin':
        out['pin'] = [x for x in out['pin'] if x != name]
    else:
        value = body.get('value', '')
        if not isinstance(value, str) or len(value) > MAX_LEN or not _utf8_ok(value):
            return None, 'invalid value'
        if value:
            out['group'][name] = value
        else:
            out['group'].pop(name, None)
    return clean(out)


def clean(obj):
    """Validate {"pin": [names], "group": {name: label}}; return (cfg, error)."""
    if not isinstance(obj, dict) or set(obj) - {'pin', 'group'}:
        return None, 'body must be {"pin": [...], "group": {...}}'
    pin = obj.get('pin', [])
    group = obj.get('group', {})
    if not isinstance(pin, list) or len(pin) > MAX_ITEMS or not all(
            isinstance(x, str) and 0 < len(x) <= MAX_LEN and _utf8_ok(x) for x in pin):
        return None, 'invalid pin list'
    if not isinstance(group, dict) or len(group) > MAX_ITEMS or not all(
            isinstance(k, str) and 0 < len(k) <= MAX_LEN and _utf8_ok(k)
            and isinstance(v, str) and len(v) <= MAX_LEN and _utf8_ok(v) for k, v in group.items()):
        return None, 'invalid group map'
    out = {'pin': pin, 'group': {k: v for k, v in group.items() if v}}
    try:
        size = len(json.dumps(out, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
    except UnicodeEncodeError:
        return None, 'invalid encoding'
    if size > MAX_BYTES:
        return None, 'config too large'
    return out, None


def read_cfg(path):
    """Return (cfg, state): state None=ok, 'missing', or 'unreadable' (bad type/size/content)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return {'pin': [], 'group': {}}, 'missing'
    except OSError:
        return None, 'unreadable'
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
        return None, 'unreadable'
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        return None, 'unreadable'
    try:
        with os.fdopen(fd, 'rb') as fh:
            raw = fh.read(MAX_BYTES + 1)
    except (OSError, ValueError):
        return None, 'unreadable'
    if len(raw) > MAX_BYTES:
        return None, 'unreadable'
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, 'unreadable'
    cfg, err = clean(data)
    if err:
        return None, 'unreadable'
    return cfg, None


def _write_tmp(path, payload):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.{os.urandom(4).hex()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(payload)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp


def write_cfg(path, cfg):
    payload = json.dumps(cfg, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    tmp = _write_tmp(path, payload)
    try:
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def create_cfg(path, cfg):
    """Atomically create path only if absent; False when another writer won or link is unsupported."""
    payload = json.dumps(cfg, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    tmp = _write_tmp(path, payload)
    try:
        os.link(tmp, path)
        return True
    except OSError:
        # FileExistsError (another writer won) or no atomic no-replace primitive: refuse
        # creation rather than exposing a partially written file at the final path.
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def creation_allowed(data_dir):
    """True only when the collector verified there is no legacy pin/group to migrate.

    A missing sidecar may be created from empty defaults only when the published snapshot
    says overrides_state == 'empty'. A missing/unreadable status, an unreadable legacy
    projects.json, a failed seed, an invalid sidecar, or a state that implies a sidecar
    should exist are all refused until a publish settles the migration.
    """
    if not data_dir:
        return False
    p = os.path.join(data_dir, 'status.json')
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 8 * 1024 * 1024:
            return False
        with open(p, 'rb') as fh:
            raw = fh.read(8 * 1024 * 1024 + 1)
    except (OSError, ValueError):
        return False
    if len(raw) > 8 * 1024 * 1024:
        return False
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False
    return isinstance(data, dict) and data.get('overrides_state') == 'empty'


def handle_action(path, body, data_dir=None):
    """Apply a field-level action under the write lock; return (http_code, payload)."""
    with _LOCK:
        for _ in range(2):
            cfg, state = read_cfg(path)
            if state == 'unreadable':
                # An existing but unreadable/invalid file is never replaced by an empty map.
                return 500, {'error': 'config unreadable, refusing to overwrite'}
            if state == 'missing' and not creation_allowed(data_dir):
                return 409, {'error': 'overrides migration incomplete; refusing to create a config'}
            new_cfg, err = apply_action(cfg, body)
            if err:
                return 400, {'error': err}
            try:
                if state == 'missing':
                    if not create_cfg(path, new_cfg):
                        again, state2 = read_cfg(path)
                        if state2 == 'missing':
                            return 500, {'error': 'create failed'}
                        continue   # another writer (e.g. the legacy seed) won: re-read and merge
                    return 200, new_cfg
                write_cfg(path, new_cfg)
            except (OSError, UnicodeEncodeError):
                return 500, {'error': 'save failed'}
            return 200, new_cfg
        return 500, {'error': 'save failed'}


def make_handler(data_dir, cfg_path):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=data_dir, **kw)

        def log_message(self, fmt, *args):
            pass

        def _json(self, code, payload):
            body = json.dumps(payload).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split('?')[0] == '/api/overrides':
                with _LOCK:
                    cfg, state = read_cfg(cfg_path)
                if state == 'unreadable':
                    self._json(500, {'error': 'config unreadable'})
                elif state == 'missing' and not creation_allowed(data_dir):
                    self._json(409, {'error': 'overrides migration incomplete'})
                else:
                    self._json(200, cfg)
                return
            super().do_GET()

        def do_POST(self):
            if self.path.split('?')[0] != '/api/overrides':
                self._json(404, {'error': 'not found'})
                return
            # CSRF guard: custom header + exact Origin (scheme/host/port)
            if self.headers.get('X-Requested-With') != 'agent-dashboard':
                self._json(403, {'error': 'forbidden'})
                return
            if self.headers.get('Origin') != 'http://' + (self.headers.get('Host') or ''):
                self._json(403, {'error': 'forbidden'})
                return
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BYTES:
                self._json(400, {'error': 'invalid length'})
                return
            try:
                body = json.loads(self.rfile.read(length).decode('utf-8'))
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._json(400, {'error': 'invalid JSON'})
                return
            code, payload = handle_action(cfg_path, body, data_dir)
            self._json(code, payload)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='/data')
    ap.add_argument('--cfg', default=os.environ.get('OVERRIDES_FILE', '/cfg/overrides.json'))
    ap.add_argument('--bind', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=8787)
    args = ap.parse_args()
    ThreadingHTTPServer((args.bind, args.port), make_handler(args.data, args.cfg)).serve_forever()


if __name__ == '__main__':
    main()
