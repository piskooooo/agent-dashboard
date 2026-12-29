#!/bin/sh
# Publish a fresh dashboard snapshot into the share served by the Unraid
# agent-dashboard container. Runs on the Mac (launchd or manually).
# Usage: publish.sh [DEST_DIR]   (default /Volumes/Projects/agent-dashboard-data)
set -eu
REPO=$(cd "$(dirname "$0")/.." && pwd)
DEST=${1:-/Volumes/Projects/agent-dashboard-data}
STAGE=$(mktemp -d "${TMPDIR:-/tmp}/agent-dashboard-pub.XXXXXX")
trap 'rm -rf "$STAGE"' EXIT

cp "$REPO/template.html" "$STAGE/template.html"
cp "$REPO/serve.py" "$STAGE/serve.py"
cd "$REPO"
mkdir -p "$DEST"
AGENT_DASHBOARD_SERVED_DIR="$DEST" AGENT_DASHBOARD_OVERRIDES="${OVERRIDES_FILE:-$DEST/../agent-dashboard-config/overrides.json}" python3 collect.py --days "${DAYS:-7}" --out-dir "$STAGE" >/dev/null
test -s "$STAGE/status.json"
test -s "$STAGE/dashboard.html"

for f in status.json dashboard.html serve.py; do
  cp "$STAGE/$f" "$DEST/.$f.$$.tmp"
  mv -f "$DEST/.$f.$$.tmp" "$DEST/$f"
done
