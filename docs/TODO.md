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
- [x] Add browser-level regression tests for the template (fold/scroll preservation, filters
      remain; Chrome CDP hold/refusal and Pin/Group flows are already covered)
- [x] Pin button directly on each tile/icon (always visible, click pins/unpins without
      expanding; tile stays clickable to expand; no right-click context menu)
- [x] Group field: explicit Save button while typing, plus a picker of existing group names
- [x] Clear visual separation between grouped sections and ungrouped projects
- [x] Make the Pinned section and each group section collapsible (persist open/closed state)
- [x] Tighten layout: cut the tile dead space and the large empty margins/space around and
      below the grid so more projects fit on screen
- [x] Sub-groups: nested group paths in the group field ("Parent/Child") rendered as nested
      collapsible sections
- [x] Filled section header bars and one-tile-column indentation for sub-group sections
