# BitBake Dashboard (`bbdash`) — Design

Status: draft v1 · 2026-07-26 · implements `requirements.md`

## Architecture

One core collector produces a versioned JSON **Snapshot**; every interface is
a thin consumer of it. This is the load-bearing decision: CLI, MCP, SSH
remote, and the dashboard never grow their own collection logic.

```
                 ┌────────────────────────────┐
                 │  bbdash.collector (stdlib)  │  procfs scan + artifact parse
                 │  → Snapshot (JSON)         │  single-file exportable (SSH)
                 └────────────┬───────────────┘
        ┌──────────────┬──────┴──────┬───────────────┐
     CLI (M1)       MCP (M2)     SSH merge (M3)   HTTP (M4)
   typer + rich    mcp SDK      ssh host python3   FastAPI
```

Package layout (uv project, `bbdash` console script):

```
pyproject.toml
src/bbdash/
  collector/           # stdlib-only, no third-party imports
    __init__.py        # collect(roots, level=1|2|3) -> Snapshot
    procscan.py        # /proc discovery
    artifacts.py       # cooker log / console log / buildstats / conf parsers
    model.py           # dataclasses + to_json/from_json, SCHEMA_VERSION
  cli.py               # typer commands: list/status/watch/history
  render.py            # rich tables, watch loop
tests/
  fixtures/            # recorded build trees + fake /proc (see Testing)
  test_*.py
```

## Progressive collection levels (R9)

Collection cost is tiered so the overview stays interactive; each level
includes everything below it, and results are reused within an invocation.

| Level | Adds | Sources touched | Budget |
|---|---|---|---|
| **L1 overview** | state, targets, progress, config summary incl. `SSTATE_DIR`/`DL_DIR`, shared-resource flags | `/proc` scan, `bitbake.lock`, tail windows of cookerdaemon + console logs, `conf/*.conf` scrape | < 200 ms total |
| **L2 detail** | worker/task attribution, in-flight tasks, recent task durations, host pressure | worker child PPID walk, latest `buildstats/<ts>/` dir only, `reduced_proc_stat.log` tail | < 1 s per build |
| **L3 deep** | full history, per-task drill-down, log excerpts | all `buildstats/*` timestamps, larger log windows | unbounded, explicit |

CLI mapping: `list`=L1, `status`/`watch`=L2, `history`/task views=L3;
`--detail`/`--fast` override. `watch` keeps per-cycle work at L2 with
remembered file offsets so refresh cost is incremental, not proportional to
log size.

## Data sources (all passive)

| Fact | Source | Notes |
|---|---|---|
| Server/worker/client PIDs | `/proc/*/comm`, `cmdline` | titles: `bitbake-server`, `bitbake-worker`; knotty client keeps original argv |
| Build dir per process | `/proc/PID/cwd`, `cmdline`, `environ` (`BBPATH`) | cwd of server is BUILDDIR; environ may be unreadable (degrade) |
| Live task processes | children of workers via `/proc/*/stat` PPID tree | one direct-child fork per concurrently-running task (`BB_NUMBER_THREADS`-bounded), attributed independently; infer `recipe:task` from a cwd found anywhere in that fork's own subtree (`tmp/work/.../temp`), never dropped just because no hint is found |
| Build state, targets | `bitbake-cookerdaemon.log` tail | `buildTargets [...]` lines carry targets incl. `mc:`; `Exiting` ⇒ finished |
| Progress, task events, errors | `tmp/log/cooker/<MACHINE>/console-latest.log` tail | `NOTE: Running task N of M (…)`, `ERROR:`, `Tasks Summary` |
| Per-task timing, in-flight tasks | `tmp/buildstats/<ts>/<recipe>/<task>` | file has `Started:` but no `Ended:` ⇒ in flight; durations for history |
| Host pressure during build | `tmp/buildstats/<ts>/reduced_proc_stat.log` + `/proc/stat`, `/proc/meminfo` | 1 Hz system CPU fractions |
| MACHINE/DISTRO | `console-latest.log`'s "Build Configuration" banner (head window), falling back to `conf/*.conf` scrape | banner carries bitbake's actually-resolved values; `conf/*.conf` frequently doesn't set these directly (template/include chain the scraper doesn't follow) |
| `BB_NUMBER_THREADS`, `PARALLEL_MAKE`, `SSTATE_DIR`, `DL_DIR` | `conf/local.conf`, `conf/site.conf`, `conf/auto.conf` | naive key = value scrape with one-pass `${VAR}` expansion, best-effort only (no tinfoil); verified sufficient for bitbake-setup trees, whose per-build `conf/site.conf` carries absolute `SSTATE_DIR`/`DL_DIR`; confirmed absent from the Build Configuration banner too, so these stay `null` (R1.5) when a build's conf files genuinely never set them |
| `TMPDIR` | `conf/*.conf` scrape, falling back to `<build_dir>/tmp` when that directory is confirmed present on disk | `bitbake.conf` defaults `TMPDIR` to `${TOPDIR}/tmp`; not a guess since the directory's existence is verified, not assumed |
| Lock liveness | `bitbake.lock` + `/proc` cross-check | never trust the lock alone (stale-lock state) |

Environment facts this design encodes (verified on this machine 2026-07-26):

- Cooker daemons exit immediately after the client disconnects (no
  `BB_SERVER_TIMEOUT`), so process scanning alone misses builds by seconds —
  artifact parsing is co-equal, not a fallback.
- `bitbake-setup` layouts nest builds as `<root>/<config>/build`; config
  should accept roots and glob for `conf/bblayers.conf` (bounded depth).
- `rm_work` is in use: `tmp/work` contents vanish; never assume workdirs
  persist.
- Multiconfig targets (`mc:machine-a:…`) appear in daemon-log `buildTargets`
  and task names; the model carries `mc` as a first-class field.
- BitBake starts exactly one persistent `bitbake-worker` *process* per
  multiconfig (`bb.runqueue.RunQueue.start_worker`), not one per
  `BB_NUMBER_THREADS` or per core — confirmed by reading `lib/bb/runqueue.py`
  in a real checkout. That single process forks a child per *concurrently
  running task*, up to `BB_NUMBER_THREADS` at once; each fork keeps
  `bitbake-worker` in its cmdline (so procscan's dedup still correctly
  excludes it from the top-level worker count) but its own process title may
  or may not be renamed to the recipe name. Uncorrected — matching only the
  first fork found — this under-reports every worker running more than one
  task at a time; confirmed on a live build where a single worker had 7
  simultaneous task-forks. Fakeroot/pseudo-wrapped tasks (`do_install`,
  `do_package`, …) add extra nested `bitbake-worker`-cmdline levels between
  the persistent worker and the process whose cwd carries the recipe hint —
  the hint search must walk the whole fork's subtree, not just its direct
  process. Confirmed against a live build that a fresh task's buildstats
  file is written incrementally (may hold only `Event: TaskStarted`/
  `Started:` with no identifying line yet), so task identity must come from
  the file's path (directory=build_id, filename=task), never from its
  content; a fork with no resolvable identity at all is still reported
  (`pid` set, `recipe`/`task` `null`) rather than dropped (R1.5).
- `bb.tinfoil.Tinfoil` (M5) resolves `conf/bblayers.conf` relative to the
  *process's cwd*, not any argument — the subprocess must run with
  `cwd=build_dir`. It computes its own bitbake `bin/` path relative to
  `tinfoil.py`'s own file location, so the only wiring bbdash needs is
  putting `<bitbake_dir>/lib` on `sys.path` before `import bb.tinfoil`.
  Verified by reading `lib/bb/tinfoil.py`/`lib/bb/main.py` in a real
  checkout (read-only; never executed against a live build) — the bitbake-
  setup convention here nests it as `<root>/layers/bitbake`, sibling to the
  other layers under `<root>/layers/`, distinct from the more common
  poky-style `poky/bitbake` alongside `poky/meta`. `find_bitbake_dir`
  handles both by walking a bounded number of ancestor levels of both
  `build_dir` and each layer path declared in `bblayers.conf` looking for a
  `bitbake` sibling — best-effort, not exhaustive; `--bitbake-dir` is the
  override for anything else.

## Snapshot schema (v1, sketch)

```jsonc
{
  "schema_version": 1,
  "host": "hostname",
  "collected_at": "2026-07-26T09:49:00-07:00",
  "builds": [{
    "build_dir": "/…/sample-yocto-sitl/build",
    "root": "sample-yocto-sitl",
    "state": "running",            // R3.2 enum
    "state_evidence": ["server-pid-alive", "console-task-note<30s"],
    "server": {"pid": 292830, "started_at": "…", "cpu_pct": 12.0, "rss_kb": 0},
    "targets": ["mc:machine-a:sample-firmware"],
    "config": {"machine": "qemux86-64", "distro": "…", "bb_number_threads": "8",
               "sstate_dir": "/…/bitbake-builds/.sstate-cache",
               "dl_dir": "/…/bitbake-builds/.bitbake-setup-downloads",
               "tmpdir": "/…/build/tmp"},
    "sources": {"procfs": "ok", "cookerdaemon_log": "ok",
                "console_log": "ok", "buildstats": "absent",
                "conf": "ok"},   // R1.5 data-gap map: ok|absent|unreadable
    "progress": {"current": 512, "total": 2041},
    "workers": [{"pid": 0, "cpu_pct": 0, "rss_kb": 0,
                 "tasks": [{"recipe": "sample-firmware", "task": "do_compile",
                            "mc": "machine-a", "pid": 0, "started_at": "…"}]}],
    "recent_tasks": [{"recipe": "…", "task": "…", "outcome": "ok",
                      "duration_s": 12.3}],
    "errors": ["ERROR: Nothing PROVIDES …"],
    "buildstats_dir": "tmp/buildstats/20260726134405"
  }],
  "shared": [                      // R3.9: cross-build resource sharing
    {"kind": "sstate", "path": "/…/bitbake-builds/.sstate-cache",
     "builds": ["/…/sample-yocto-sitl/build", "/…/…machine-a…/build"]},
    {"kind": "downloads", "path": "/…/.bitbake-setup-downloads",
     "builds": ["…"]}
  ]
}
```

`schema_version` gates compatibility; additive changes don't bump it,
breaking changes do. This schema is the contract for `--json`, MCP tool
results, SSH transport, and the dashboard API.

Degradation contract (R1.5): every field fed by an optional source is
nullable, and the `sources` map says why it's null (`absent` = feature not
enabled / file legitimately gone, e.g. no buildstats class, `rm_work` deleted
task logs; `unreadable` = permission or I/O error). Renderers show gaps as
"n/a (buildstats disabled)"-style annotations, never as zeros. The map is
also level-gated: a key only appears once its source has actually been
consulted at the requested level (e.g. `buildstats` is absent from the dict
entirely at L1, not falsely reported `"absent"`, since L1 never reads it).

`shared` only lists a resource once ≥2 builds reference the identical path;
a build with a unique sstate/downloads dir simply isn't mentioned.

## State derivation

```
server pid alive?
├─ yes → cookerdaemon tail says Parsing→ parsing; buildTargets active → running;
│        idle + lock held → idle-server
└─ no  → bitbake.lock present but no owner → stale-lock
         console-latest.log tail: "Tasks Summary … all succeeded" → finished
                                   trailing ERROR/Summary: N task(s) failed → failed
         nothing conclusive → unknown
```

Each state carries `state_evidence` so users (and LLMs) can judge confidence.

## CLI UX

- `bbdash list` — table: BUILD DIR · STATE · TARGETS · PROGRESS · WORKERS ·
  AGE, plus a shared-resource footnote (e.g. `†` on builds sharing an sstate
  cache/downloads dir). L1 only — must feel instant.
- `bbdash status [DIR]` — sections: identity/state, targets/config (incl.
  `SSTATE_DIR`, `DL_DIR`, `TMPDIR`, sharing), workers ▸ live tasks, recent
  tasks, last errors, data-gap notes for absent sources.
- `bbdash watch` — `rich.live` full-screen refresh (default 2 s, `--interval`),
  reuses `status` rendering.
- `bbdash history` — one row per `tmp/buildstats/<ts>` with duration, task
  count, outcome (outcome inferred from matching console log window).
- Global flags: `--json`, `--root PATH` (repeatable), `--no-procfs` (artifact
  scan only, used by tests), `--host NAME` (repeatable)/`--all-hosts` (M3).

`--host`/`--all-hosts` is wired up on `list` only, not `status`/`watch`/
`history`. Those three resolve "which build" from a local directory
(`find_enclosing_build_dir`, cwd-relative) — a semantic that doesn't
generalize to "which build, on which host" without materially more design
(does `DIR` mean a path on the remote host? matched by suffix? by root
label?). `list --all-hosts` is the actual multi-machine use case (a combined
overview); deep-diving one remote build can already be done today by
`ssh`-ing there directly and running `bbdash status` locally on the remote,
so nothing is lost, just not yet automated through one command.

## Testing strategy

- **Fixture-first**: `tests/fixtures/<scenario>/` contains a pruned build-dir
  copy (logs, buildstats, conf — sanitized, small) plus `proc.json`
  describing a fake process table. `procscan` and `artifacts` take injectable
  roots (`proc_root=`, real-vs-fake clock) so scenarios are replayable.
- Scenarios to record from the real trees (read-only copies): running build
  with workers, finished-ok, failed (`Nothing PROVIDES`), stale lock,
  idle bitbake-setup tree, multiconfig build. Synthesized degradation
  scenarios: buildstats disabled, `rm_work`-deleted workdirs/task logs,
  rotated console logs, unreadable environ.
- A `scripts/record-fixture.py` helper snapshots a live build dir into a
  fixture (copies only known small files; never writes to the source).
- No test, ever, touches a real build dir or `/proc` of a real build.

## Dependencies

- Runtime (CLI): `typer`, `rich`. Collector: stdlib only (hard rule, enforced
  by a test that imports `bbdash.collector` with third-party modules blocked).
- Dev: `pytest`, `ruff`. Later: `mcp` (M2), `fastapi`+`uvicorn` (M4).
- Python ≥ 3.10 (matches BitBake's floor; remotes may be older distros).

## Milestones

1. **M1 — Passive local CLI** (R1–R4): collector + list/status/watch/history.
2. **M2 — MCP server** (R5): stdio server wrapping the collector.
3. **M3 — Remote SSH** (R6): single-file collector export + host fan-out.
4. **M4 — Web dashboard** (R7): FastAPI + auto-refresh page.
5. **M5 — Tinfoil inspect** (R8.1): idle-only, explicit invocation.
6. **M6 — Event-stream client** (R8.2): research spike — concluded **not
   recommended**; see `specs/spike-m6-event-stream.md`. The server accepts
   exactly one controller connection at a time, so "attach a read-only
   observer alongside a running build" isn't a mode the protocol has; no
   `--attach-events` feature was built.

## Open questions

- Worker→task attribution when a task process's cwd is already deleted by
  `rm_work` mid-read (fall back to buildstats in-flight files).
- Whether `environ` reading requires same-user (yes; document that bbdash
  reports other users' builds with reduced detail).
- History per-run outcome: `bbdash history` (M1) reports task count and
  duration from buildstats alone; it does not yet correlate each historical
  run against its matching rotated console log to report success/failure.
  Worth doing once there's a real need — matching a `tmp/buildstats/<ts>`
  run to the right `tmp/log/cooker/<machine>/<ts'>.log` requires a
  timestamp-proximity heuristic since the two aren't the same clock.
