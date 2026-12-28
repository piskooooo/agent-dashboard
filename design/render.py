#!/usr/bin/env python3
"""Render a design draft: inject status.json into a template from design/."""
import json
import os
import pathlib
import sys
import tempfile

here = pathlib.Path(__file__).resolve().parent
root = here.parent
name = sys.argv[1] if len(sys.argv) > 1 else "template-v3.html"
out = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "preview-v3.html")
if out.is_absolute() or '..' in out.parts:
    sys.exit('Refusing non-local preview path')
dest = (here / out).parent.resolve(strict=True) / out.name
if not dest.is_relative_to(here) or dest.is_symlink():
    sys.exit('Refusing external or linked preview path')

status = json.loads((root / "status.json").read_text())
tpl = (here / name).read_text()
payload = json.dumps(status).replace("<", r"\u003c")
tmp = tempfile.NamedTemporaryFile(mode='w', dir=dest.parent, prefix='.preview-', suffix='.tmp', delete=False)
try:
    with tmp:
        tmp.write(tpl.replace("__STATUS_JSON__", payload))
    if dest.is_symlink():
        sys.exit('Refusing linked preview path')
    os.replace(tmp.name, dest)
finally:
    pathlib.Path(tmp.name).unlink(missing_ok=True)
print("wrote", here / out, "bytes", len(payload))
