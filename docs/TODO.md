# TODO

- [x] Read Hermes + Codex session stores read-only and group by project
- [x] Progress bar from docs/TODO.md checkboxes
- [x] Tile grid UI: project tiles with icon, activity dot, TODO %, click to expand sessions + checklist
- [x] Project icons from each repo's own logo (a named logo beats a stock template favicon)
- [x] Every git repo under ~/Documents gets a card, even with no sessions or TODO list
- [x] Package as a Docker container (paths configurable via AGENT_DASHBOARD_* env vars)
- [x] Serve from the Unraid NAS: Mac collects via scripts/publish.sh, NAS container serves :8787
- [x] Homarr-style tiles (icon, name, status dot), emoji fallback icons, teal done %
- [x] Website links from sites.json, overrides file, state filters, 14-day history sparkline, staleness marker
- [x] Pin projects and sort groups in the grid (read from projects.json)
- [x] In-page Pin + Group editor (serve.py /api/overrides + overrides.json sidecar) — built,
      independent review PASS, deployed to the NAS
- [x] Swap the NAS container to serve.py + rw /cfg mount, publish, verify
- [ ] Add browser-level regression tests for the template (fold/scroll preservation, filters
      remain; Chrome CDP hold/refusal and Pin/Group flows are already covered)
- [ ] Parked: launch Hermes/Codex from a cart (a browser page cannot reach the CLIs; see README)
