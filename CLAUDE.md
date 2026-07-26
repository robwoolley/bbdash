# BitBake Dashboard (`bbdash`)

Passive monitor for concurrent BitBake builds (CLI now; MCP, SSH, dashboard
later). Spec-driven: `specs/requirements.md` (what), `specs/design.md` (how),
`specs/tasks.md` (checkbox plan — the source of truth for what to do next).

## Hard rules

- **Never interfere with builds.** No connecting to `bitbake.sock`, no
  bitbake/tinfoil commands against live build dirs, no writes inside any
  build directory. Observation is `/proc` + read-only file access only.
- Real build trees for manual verification (READ-ONLY):
  - `/home/builder/Projects/sample-yocto/bitbake-builds/sample-yocto-sitl/build`
  - `/home/builder/Projects/sample-yocto/bitbake-builds/meta-sample-machine-qemuarm/build`
- Automated tests run only against `tests/fixtures/`, never real builds or
  real `/proc` bitbake processes.
- `src/bbdash/collector/` is stdlib-only (it gets shipped over SSH as a single
  file in M3). Third-party deps live in the CLI/render/MCP layers.

## Workflow

- Pick the next unchecked task in `specs/tasks.md` (top-to-bottom within the
  current milestone); implement with tests; check it off in the same change.
- If implementation must diverge from `specs/design.md`, update the spec
  first (or in the same commit), don't let them drift.
- Commands: `uv run pytest` · `uv run ruff check` · `uv run bbdash …`.
- Commit after every completed task (tests passing, task checked off in the
  same commit). Message: professional, explains why not just what;
  `Signed-off-by: Rob Woolley <rob.woolley@windriver.com>` and
  `Co-Authored-By: Claude <noreply@anthropic.com>` trailers.
- Snapshot JSON is a versioned compatibility surface (`SCHEMA_VERSION` in
  `model.py`): additive changes fine; breaking changes bump the version and
  `specs/design.md`.
- Collection is leveled (L1 overview / L2 detail / L3 deep — R9): keep L1
  under 200 ms, never add expensive reads to a lower level.
- Degrade, don't guess (R1.5): optional sources (buildstats, `rm_work`-deleted
  logs) go missing routinely; report explicit data gaps via the `sources`
  map, never zeros.

## Environment notes (why the design looks like this)

- Cooker daemons here exit seconds after a build ends — artifact parsing
  (cooker/console logs, buildstats) is co-equal with process scanning.
- Builds are `bitbake-setup` trees (`<root>/<config>/build`), use
  multiconfig (`mc:…` targets) and `rm_work` (workdirs vanish mid-build).
- Stale `bitbake.lock` files exist (e.g. `~/Projects/bitbake-src-checkout`);
  always cross-check locks against `/proc`.
