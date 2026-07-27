# BitBake Dashboard (`bbdash`) — Task Plan

Rules: work top-to-bottom within a milestone; check items off as they land
with their tests; update `design.md` first when implementation diverges.

## M1 — Passive local CLI

### Project scaffolding
- [x] `uv init` project: `pyproject.toml` (name `bbdash`, console script
      `bbdash`), `src/` layout, `ruff` + `pytest` config, Python ≥ 3.10.
- [x] CI-less quality gate: `uv run pytest` and `uv run ruff check` documented
      in CLAUDE.md.

### Collector core
- [x] `model.py`: Snapshot/Build/Worker/Task dataclasses, `SCHEMA_VERSION = 1`,
      `to_json`/`from_json` round-trip test.
- [x] Stdlib-purity test: importing `bbdash.collector` with third-party
      imports blocked succeeds.
- [x] `procscan.py`: enumerate `/proc`, classify bitbake server/worker/client
      processes, resolve build dir (cwd → cmdline → environ), build PPID tree
      for worker children; injectable `proc_root`; unit tests on fake proc
      fixture.
- [x] `artifacts.py`: cookerdaemon log parser (targets incl. `mc:`, lifecycle
      events, exit) with tail-window reading (never full-file for big logs).
- [x] `artifacts.py`: console-latest.log parser (progress `N of M`, task
      NOTEs, ERRORs, Tasks Summary) across all `tmp/log/cooker/<machine>/`.
- [x] `artifacts.py`: buildstats parser — latest run dir, in-flight tasks
      (Started without Ended), completed durations, `reduced_proc_stat.log`.
- [x] `artifacts.py`: conf scraper (`local.conf`/`site.conf`/`auto.conf` →
      MACHINE, DISTRO, BB_NUMBER_THREADS, PARALLEL_MAKE, TMPDIR, SSTATE_DIR,
      DL_DIR) with one-pass `${VAR}` expansion.
- [x] `collector.collect(roots, level)`: merge procfs + artifacts, derive
      state per design state machine with `state_evidence`; discovery of
      build dirs under roots (glob `conf/bblayers.conf`, bounded depth);
      stale-lock detection; L1/L2/L3 gating of which sources are touched.
- [x] Per-build `sources` map + nullable-field degradation (R1.5): absent
      buildstats, `rm_work`-deleted logs, rotated console logs all yield
      useful reports with explicit gaps.
- [x] Cross-build shared-resource detection (`shared` snapshot section:
      sstate cache, downloads dir).
- [x] L1 latency check: `collect(level=1)` over all fixtures < 200 ms
      (pytest guard with generous CI margin).

### Fixtures
- [x] `scripts/record-fixture.py`: read-only snapshot of a build dir
      (allow-listed small files) + optional live `/proc` capture to
      `proc.json`.
- [x] Record fixtures from the real trees (READ-ONLY): finished build
      (sample-yocto-sitl, all 2717 tasks succeeded), stale lock + garbage
      cookerdaemon.log (`~/Projects/bitbake-src-checkout`), unknown/no-console-log
      (meta-sample-machine-qemuarm — bitbake failed during
      dependency resolution before tmp/ existed, so no log ever recorded the
      "Nothing PROVIDES" error bitbake printed to its own stdout; UNKNOWN is
      the honest state here, not FAILED). A running-build fixture was not
      captured — the live build stopped again before recording started;
      state/worker/task derivation for the running/parsing states was
      instead validated directly against that live build (see collector
      commit) and is covered by synthetic scenarios in test_collector.py.
- [x] Degradation scenarios (buildstats disabled, no console log, no
      cookerdaemon log) are covered inline in test_collector.py/
      test_console_log.py rather than as separate static fixture
      directories — equivalent coverage, avoids low-value duplication of
      what's already a single-file synthetic build in each test.
- [x] Scenario tests: `tests/test_fixture_scenarios.py`, one test per real
      fixture asserting derived state/targets/progress/recent_tasks;
      failed-with-Tasks-Summary and failed-with-ERROR-no-summary states are
      covered by synthetic scenarios in test_collector.py (both real trees'
      current logs reflect a finished or too-early-to-fail state, not a
      captured mid-build task failure).

### CLI
- [x] `cli.py` with typer: global `--json`, `--root`, `--no-procfs`; exit
      codes 0/1/2.
- [x] `bbdash list` (L1) + rich table renderer incl. shared-resource marker.
- [x] `bbdash status [DIR]` (L2) detailed renderer incl. sstate/downloads
      dirs and data-gap annotations.
- [x] `bbdash history [DIR]` (L3) from buildstats timestamps (task count +
      duration; per-run outcome correlation against the historical console
      log is deferred — see design.md open questions).
- [x] `bbdash watch` (L2; `rich.live`, `--interval`, min 1 s). NOTE: each
      cycle currently re-runs a full `collect()` rather than memoizing file
      offsets between cycles — `read_tail`'s bounded reads keep it fast
      enough at current fixture/build scale, but true incremental reuse
      (R9.3) is not yet implemented; revisit if `watch` shows up hot in
      profiling on a much larger build tree.
- [x] `--detail`/`--fast` level-override flags.
- [x] `~/.config/bbdash/config.toml` loading (roots, interval) via `tomllib`
      (with a `tomli` fallback dependency for Python 3.10, where `tomllib`
      doesn't exist yet).
- [x] Docs: README with install (`uv tool install`), usage, JSON schema
      reference.
- [x] Manual acceptance run against the two live build dirs (read-only),
      results noted in `specs/acceptance-m1.md`.

## M2 — MCP server
- [x] Add `mcp` extra; `bbdash mcp` stdio entry point.
- [x] Tools: `list_builds`, `build_status`, `list_tasks`, `build_history`,
      `tail_log(build_dir, n)` — all read-only wrappers over the collector.
- [x] MCP tool descriptions written for LLM consumers (units, enums, evidence
      semantics).
- [x] Register/verify with Claude Code (`claude mcp add`), record transcript
      of example queries in `specs/acceptance-m2.md`.

## M3 — Remote SSH
- [x] Build single-file collector export (stdlib-only guarantee pays off);
      `python3 -` transport over `ssh`; JSON Snapshot back.
- [x] `hosts` table in config.toml (host, user, roots, ssh opts).
- [x] Parallel fan-out with per-host timeout; partial results on failure.
- [x] CLI/MCP grow `--host/all-hosts` dimensions; snapshot `host` field used
      (scoped to `list`/`list_builds` — see design.md's "CLI UX" note on
      why `status`/`watch`/`history` stay local-only for now).

## M4 — Web dashboard
- [x] `bbdash serve`: FastAPI, `/api/snapshot`, localhost bind default.
- [x] Single-page auto-refresh overview (builds × hosts, task drill-down).

## M5 — Tinfoil inspect (opt-in)
- [x] Idle-check guard (refuse if any evidence of an active build).
- [x] `bbdash inspect DIR --recipe X` (recipe info, depends) via tinfoil in
      a subprocess with the build's own bitbake. NOTE: the real tinfoil
      execution path (bitbake-dir discovery + subprocess plumbing were
      verified separately; the actual `import bb.tinfoil` call was not run
      against a real build in this pass — see specs/acceptance-m5.md).

## M6 — Event-stream client (research)
- [x] Spike: read-only UI handler attach behavior (never on the acceptance
      trees, and — see specs/spike-m6-event-stream.md — no build, scratch
      or otherwise, needed to be touched at all: reading bitbake's own
      server/event source directly answered the safety question). Finding:
      the protocol accepts exactly one controller connection at a time
      (concurrent "read-only observer" isn't a mode that exists), and even
      a queued attach attempt can keep an idle cooker running past its
      normal exit point. **R8.2 as scoped is not recommended** — no
      `--attach-events` feature work follows from this spike.
