# BitBake Dashboard (`bbdash`): Requirements

Status: draft v1 · 2026-07-26

## Purpose

A tool that reports on concurrent BitBake builds running in independent project
directories on a machine — which builds are running, their workers, and their
tasks — without interfering with those builds in any way. Local monitoring
first; remote (SSH), MCP, and dashboard interfaces in later milestones.

## Definitions

- **Build directory**: a BitBake `BUILDDIR` (contains `conf/`, `bitbake.lock`,
  `bitbake-cookerdaemon.log`, `tmp/`). Example on this machine:
  `~/Projects/sample-yocto/bitbake-builds/sample-yocto-sitl/build`.
- **Build root**: a directory that may contain several build directories
  (e.g. a `bitbake-setup` tree like `~/Projects/sample-yocto/bitbake-builds/`).
- **Snapshot**: the JSON document describing all discovered builds at one
  point in time (schema in `design.md`).

## R1 — Non-interference (hard constraint)

1. The tool SHALL only observe builds through read-only filesystem access
   (`/proc`, build-directory files) in its default modes.
2. The tool SHALL NOT connect to `bitbake.sock`, send commands to a cooker,
   register UI/event handlers, take locks, or write inside any build
   directory.
3. The tool SHALL NOT hold build-directory files open in ways that block
   builds (no exclusive locks; tolerate files vanishing mid-read, e.g.
   `rm_work` deleting `tmp/work` contents).
4. Failure to read any source SHALL degrade the report, never abort it.
5. Optional sources MAY be absent — buildstats not enabled, task logs and
   workdirs deleted by `rm_work`, rotated/missing console logs — and the tool
   SHALL still produce a useful report from what remains. Missing sources
   SHALL be surfaced as explicit data gaps (per-build `sources` map in the
   Snapshot), never silently presented as empty facts (e.g. "0 tasks" when
   buildstats simply isn't enabled).

## R2 — Discovery

1. The tool SHALL discover running builds by scanning `/proc` for BitBake
   processes (`bitbake-server`, `bitbake-worker`, client `bitbake` commands)
   and resolving each to its build directory (via cwd/cmdline/environ).
2. The tool SHALL additionally discover build directories from configured
   build roots (config file + CLI args), so recently finished or idle builds
   are reported even when no process is alive.
3. The tool SHALL treat `bitbake.lock` presence as advisory only and verify
   liveness against `/proc` (stale locks exist, e.g.
   `~/Projects/bitbake-src-checkout/bitbake.lock` from months ago).
4. Two builds are independent iff their build directories differ; the tool
   SHALL report each independently and never assume only one build per
   machine or per user.

## R3 — Per-build reporting

For each discovered build the tool SHALL report, where obtainable:

1. Identity: build directory, project/root name, machine hostname.
2. State: one of `running`, `parsing`, `idle-server` (memory-resident server,
   no build), `finished`, `failed`, `stale-lock`, `unknown` — with the
   evidence used (process liveness, cooker log tail, console log tail).
3. Server: PID, start time, elapsed, CPU/RSS.
4. Targets: the requested targets (e.g. `mc:machine-a:sample-firmware`),
   including multiconfig prefixes, from the cooker/console logs.
5. Workers: each `bitbake-worker` PID with CPU/RSS and its live child task
   processes.
6. Tasks: currently executing tasks (`recipe:do_task`, multiconfig-qualified),
   started time, and overall progress (`N of M tasks`) from console log and
   buildstats; recently completed/failed tasks with durations from buildstats.
7. Config summary: `MACHINE`, `DISTRO`, `BB_NUMBER_THREADS`, `PARALLEL_MAKE`,
   `TMPDIR`, `SSTATE_DIR`, `DL_DIR` — `MACHINE`/`DISTRO` prefer
   console-latest.log's "Build Configuration" banner (bitbake's actually-
   resolved values) falling back to a `conf/*.conf` scrape (incl.
   `site.conf`/`auto.conf`, best-effort with simple `${VAR}` expansion); the
   rest are conf-scrape only. Never via tinfoil in default modes.
8. Host pressure: system CPU/mem context from `/proc` and, when present,
   the build's `buildstats/*/reduced_proc_stat.log`.
9. Shared resources: report which sstate cache and downloads directory each
   build uses, and across the snapshot flag builds that share them (common
   with bitbake-setup trees, where all configs share one `.sstate-cache` and
   `.bitbake-setup-downloads`).

## R4 — CLI (milestone 1)

1. `bbdash list` — one line per discovered build (state, targets, progress).
2. `bbdash status [DIR]` — detailed report for one build (defaults to the
   build under the current directory).
3. `bbdash watch [DIR]` — live-refreshing view (rich/textual table); passive
   polling only, default interval ≥ 2 s.
4. `bbdash history [DIR]` — past builds from `tmp/buildstats/*` timestamps and
   log rotation, with durations and outcomes.
5. Every command SHALL accept `--json` and emit the Snapshot schema — this is
   the machine/LLM interface until the MCP server exists.
6. Exit codes: 0 = ok, 1 = internal error, 2 = no builds found (scriptable).
7. Config file `~/.config/bbdash/config.toml`: build roots, poll interval,
   (later) remote hosts.

## R5 — LLM interface

1. Milestone 1: stable, documented `--json` output (Snapshot schema is a
   compatibility surface; version it).
2. Milestone 2: MCP server (`bbdash mcp`, stdio) exposing tools that wrap the
   same core: `list_builds`, `build_status`, `list_tasks`, `tail_log`,
   `build_history`. Read-only; no tool may mutate build state.

## R6 — Remote hosts (milestone 3)

1. Agentless: run the collector over SSH (`ssh host python3 - < collector`)
   and merge returned Snapshots; no daemon installation on remotes.
2. The collector SHALL therefore be a stdlib-only, single-file-exportable
   Python module (3.10+).
3. Host list and SSH options come from `config.toml`; failures on one host
   SHALL NOT block results from others.

## R7 — Web dashboard (milestone 4)

1. `bbdash serve` — local HTTP server with an auto-refreshing overview of all
   builds/hosts, reading the same core; JSON API at `/api/snapshot`.
2. Binds to localhost by default.

## R8 — Deeper inspection (milestones 5–6, opt-in only)

1. M5: `bbdash inspect` using tinfoil for metadata (recipe info, depgraphs)
   ONLY when the tool verifies no build is active in that directory, and only
   on explicit invocation. Never part of the polling loop.
2. M6 (research): read-only event-stream client (Toaster-style
   `setEventMask`) behind an explicit `--attach-events` flag with a
   documented interference warning. **Concluded not recommended** after
   the spike (`specs/spike-m6-event-stream.md`): bitbake's server accepts
   exactly one controller connection at a time, so there is no protocol
   mode corresponding to "attach as a second, read-only observer" — this
   requirement is retained here for history, not as an open feature.

## R9 — Progressive detail levels (performance)

1. Information gathering SHALL be organized in progressive levels so a quick
   high-level overview is cheap and deeper detail is opt-in:
   - **L1 overview**: process scan, lock liveness, log tails, conf scrape —
     yields state, targets, progress, sstate/downloads dirs. Target < 200 ms
     for all local builds combined.
   - **L2 detail**: adds worker/task attribution, buildstats in-flight tasks,
     recent task durations, host pressure.
   - **L3 deep**: full buildstats history walk, per-task drill-down, log
     excerpts.
2. CLI mapping: `list` = L1; `status`/`watch` = L2; `history` and per-task
   drill-down = L3. `--detail`/`--fast` flags override per command.
3. Higher levels SHALL reuse lower-level results within one invocation, and
   `watch` SHALL stay interactive by bounding per-cycle work to L2 with
   incremental reads (tail windows, remembered file offsets).

## Non-goals

- Starting, stopping, or modifying builds.
- Replacing Toaster/knotty as a build UI.
- Historical database/metrics warehouse (buildstats on disk is the store;
  aggregation beyond `history` is future work).

## Acceptance environment

The two live build trees on this machine are the ground truth for manual
verification (READ-ONLY):

- `/home/builder/Projects/sample-yocto/bitbake-builds/sample-yocto-sitl/build`
- `/home/builder/Projects/sample-yocto/bitbake-builds/meta-sample-machine-qemuarm/build`

Automated tests MUST run against recorded fixtures, never against these
directories or any live build.
