"""Passive build-state collector.

Hard rules (specs/requirements.md R1, specs/design.md):
- Read-only observation via /proc and build-directory files; never touch
  bitbake.sock or write inside a build directory.
- This package must stay stdlib-only: it is exported as a single file and
  piped over SSH to remote hosts in milestone 3.

``collect()`` is the single entry point every interface (CLI, MCP, SSH,
dashboard) consumes (specs/design.md architecture). It merges the procfs
scan (:mod:`bbdash.collector.procscan`) with build-directory artifacts
(:mod:`bbdash.collector.artifacts`) into a :class:`bbdash.collector.model.
Snapshot`, deriving each build's state per the design's state machine and
recording *why* (``state_evidence``) alongside *what* (R3.2).
"""

from __future__ import annotations

import os
import socket
from datetime import datetime, timezone

from . import artifacts, procscan
from .model import (
    Build,
    BuildConfig,
    BuildState,
    LiveTask,
    Progress,
    RecentTask,
    ServerInfo,
    SharedResource,
    Snapshot,
    SourceStatus,
    Worker,
)

DEFAULT_MAX_DEPTH = 4
RECENT_TASKS_LIMIT = 10
_SKIP_DIR_NAMES = {"tmp"}


def find_build_dirs(root: str, max_depth: int = DEFAULT_MAX_DEPTH) -> list[str]:
    """Find build directories under ``root`` (identified by conf/bblayers.conf).

    Handles both "root is itself a build dir" and bitbake-setup-style trees
    (``<root>/<config>/build``). Does not descend into a directory once it's
    recognized as a build dir, nor into hidden directories or ``tmp`` (large,
    never a build dir themselves) — keeps this bounded and fast even when a
    root contains a multi-hundred-GB sstate cache alongside build configs.
    Never follows symlinks while walking, to avoid cycles and to avoid
    escaping the root via an unrelated symlinked directory.
    """
    root = os.path.abspath(root)
    if os.path.isfile(os.path.join(root, "conf", "bblayers.conf")):
        return [root]
    if not os.path.isdir(root):
        return []

    found: list[str] = []

    def walk(path: str, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            names = sorted(os.listdir(path))
        except OSError:
            return
        for name in names:
            if name.startswith(".") or name in _SKIP_DIR_NAMES:
                continue
            sub = os.path.join(path, name)
            if os.path.islink(sub) or not os.path.isdir(sub):
                continue
            if os.path.isfile(os.path.join(sub, "conf", "bblayers.conf")):
                found.append(sub)
            else:
                walk(sub, depth + 1)

    walk(root, 0)
    return sorted(found)


def find_enclosing_build_dir(start: str) -> str | None:
    """Walk upward from ``start`` looking for a build dir (conf/bblayers.conf),
    like ``git`` finding a repo root. Used by ``bbdash status``/``watch``
    default-to-current-directory behavior (R4.2)."""
    path = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(path, "conf", "bblayers.conf")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _root_label(build_dir: str) -> str:
    if os.path.basename(build_dir) == "build":
        return os.path.basename(os.path.dirname(build_dir)) or build_dir
    return os.path.basename(build_dir)


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


# Task-exec processes run with cwd under tmp/work/<pkgarch>/<PN>/<PV>/...;
# PN matches buildstats' recipe naming (verified against a live build: both
# use PN, e.g. "libffi-native", not the recipe filename's BPN "libffi").
def _recipe_from_workdir_cwd(cwd: str) -> str | None:
    marker = "/tmp/work/"
    idx = cwd.find(marker)
    if idx == -1:
        return None
    parts = cwd[idx + len(marker) :].split("/")
    return parts[1] if len(parts) >= 2 else None


# BitBake starts exactly one persistent bitbake-worker *process* per
# multiconfig (bb.runqueue.RunQueue.start_worker: "for mc in
# self.rqdata.dataCaches: self.worker[mc] = self._start_worker(...)") --
# NOT one process per BB_NUMBER_THREADS as earlier comments in this file
# assumed. BB_NUMBER_THREADS instead bounds how many task-forks that single
# persistent process runs *concurrently* as direct children (each renaming
# its own comm to the recipe name — see procscan.py's worker-fork note,
# which already correctly excludes these forks from being separately
# classified as top-level workers). A
# worker can therefore have several simultaneously in-progress tasks, one
# per direct-child fork; each must be attributed independently; matching
# only the first one found (as this code used to) under-reports every
# worker running more than one task at a time.
def _direct_children(
    descendants: list[procscan.ProcEntry], parent_pid: int
) -> list[procscan.ProcEntry]:
    return sorted((d for d in descendants if d.ppid == parent_pid), key=lambda d: d.pid)


def _subtree_pids(descendants: list[procscan.ProcEntry], root_pid: int) -> set[int]:
    """Every pid in `descendants` whose ppid-chain (within `descendants`)
    leads back to root_pid, plus root_pid itself -- used to scope a cwd
    search to just one task-fork's own subtree, not the whole worker's."""
    by_ppid: dict[int, list[int]] = {}
    for d in descendants:
        by_ppid.setdefault(d.ppid, []).append(d.pid)
    result = {root_pid}
    stack = [root_pid]
    while stack:
        current = stack.pop()
        for child_pid in by_ppid.get(current, []):
            if child_pid not in result:
                result.add(child_pid)
                stack.append(child_pid)
    return result


def _pick_primary_console_log(
    logs: list[artifacts.ConsoleLogInfo],
) -> artifacts.ConsoleLogInfo | None:
    if not logs:
        return None
    return max(logs, key=lambda log: log.last_activity_at or "")


def _derive_state(
    server_alive: bool,
    lock_exists: bool,
    daemon: artifacts.CookerDaemonInfo | None,
    primary_console: artifacts.ConsoleLogInfo | None,
) -> tuple[BuildState, list[str]]:
    evidence: list[str] = []

    if server_alive:
        evidence.append("server-pid-alive")
        if daemon is not None:
            evidence.extend(daemon.evidence)
        if daemon is not None and daemon.parsing_state == "started":
            return BuildState.PARSING, evidence
        if daemon is not None and daemon.last_command is not None and not (
            daemon.exited_after_last_command
        ):
            return BuildState.RUNNING, evidence
        return BuildState.IDLE_SERVER, evidence

    evidence.append("no live server process")
    if lock_exists:
        evidence.append("bitbake.lock present with no owning process")
        return BuildState.STALE_LOCK, evidence

    if primary_console is None:
        evidence.append("no console log found")
        return BuildState.UNKNOWN, evidence

    if primary_console.tasks_summary is not None:
        summary = primary_console.tasks_summary
        evidence.append(f"Tasks Summary: {summary.attempted} attempted, {summary.failed} failed")
        return (BuildState.FAILED if summary.failed else BuildState.FINISHED), evidence

    if primary_console.recent_errors:
        last_error = primary_console.recent_errors[-1]
        evidence.append(f"ERROR lines present, no Tasks Summary: {last_error}")
        return BuildState.FAILED, evidence

    evidence.append("no Tasks Summary or ERROR lines found")
    return BuildState.UNKNOWN, evidence


def _collect_build(
    build_dir: str,
    procs: list[procscan.BitbakeProc],
    level: int,
    tail_bytes: int,
) -> Build:
    servers = [p for p in procs if p.kind == "server"]
    workers = [p for p in procs if p.kind == "worker"]
    server_alive = bool(servers)

    sources: dict[str, SourceStatus] = {"procfs": SourceStatus.OK}

    cookerdaemon_path = os.path.join(build_dir, "bitbake-cookerdaemon.log")
    daemon = artifacts.parse_cookerdaemon_log(cookerdaemon_path, tail_bytes)
    if daemon is not None:
        sources["cookerdaemon_log"] = SourceStatus.OK
    elif not os.path.isfile(cookerdaemon_path):
        sources["cookerdaemon_log"] = SourceStatus.ABSENT
    else:
        sources["cookerdaemon_log"] = SourceStatus.UNREADABLE

    console_logs = artifacts.parse_all_console_logs(build_dir, tail_bytes)
    cooker_dir = os.path.join(build_dir, "tmp", "log", "cooker")
    sources["console_log"] = (
        SourceStatus.OK if console_logs
        else (SourceStatus.ABSENT if not os.path.isdir(cooker_dir) else SourceStatus.UNREADABLE)
    )
    primary_console = _pick_primary_console_log(console_logs)

    conf_summary = artifacts.scrape_build_conf(build_dir)
    sources["conf"] = (
        SourceStatus.OK if os.path.isdir(os.path.join(build_dir, "conf")) else SourceStatus.ABSENT
    )

    # conf/*.conf frequently doesn't set MACHINE/DISTRO at all (they come
    # from a template/include chain the naive scraper doesn't follow) --
    # verified on both real build trees here. console-latest.log's "Build
    # Configuration" banner carries the actual resolved values bitbake used
    # for this invocation, so prefer it when present; fall back to the
    # conf-file scrape otherwise. A multiconfig build prints one banner per
    # mc (R3.4-style qualification); the default/non-mc banner is preferred,
    # falling back to whichever mc banner appeared first if that's all
    # there is -- there's no per-mc field on BuildConfig to carry more.
    machine, distro = conf_summary.machine, conf_summary.distro
    if primary_console is not None:
        banners = artifacts.read_build_configuration(primary_console.path, tail_bytes)
        banner = banners.get("") or next(iter(banners.values()), {})
        machine = banner.get("MACHINE") or machine
        distro = banner.get("DISTRO") or distro

    tmpdir = conf_summary.tmpdir
    if tmpdir is None and os.path.isdir(os.path.join(build_dir, "tmp")):
        # TMPDIR defaults to "${TOPDIR}/tmp" (bitbake.conf) and TOPDIR is
        # the build dir itself; this isn't a guess, it's confirmed present
        # on disk at exactly that path -- the same path this function
        # already found tmp/log/cooker and tmp/buildstats under, above.
        tmpdir = os.path.join(build_dir, "tmp")

    lock_exists = os.path.isfile(os.path.join(build_dir, "bitbake.lock"))
    state, evidence = _derive_state(server_alive, lock_exists, daemon, primary_console)

    server_info = None
    if servers:
        s = servers[0].entry
        server_info = ServerInfo(pid=s.pid, started_at=s.started_at, cpu_pct=s.cpu_avg_pct,
                                  rss_kb=s.rss_kb)

    targets = list(daemon.last_command.targets) if daemon and daemon.last_command else []
    progress = None
    if primary_console is not None and primary_console.progress is not None:
        progress = Progress(*primary_console.progress)
    errors = list(primary_console.recent_errors) if primary_console else []

    config_kwargs = vars(conf_summary) | {"machine": machine, "distro": distro, "tmpdir": tmpdir}
    build = Build(
        build_dir=build_dir,
        root=_root_label(build_dir),
        state=state,
        state_evidence=evidence,
        server=server_info,
        targets=targets,
        config=BuildConfig(**config_kwargs),
        sources=sources,
        progress=progress,
        errors=errors,
    )

    if level < 2:
        return build

    buildstats_dir = artifacts.find_latest_buildstats_dir(build_dir)
    buildstats_root = os.path.join(build_dir, "tmp", "buildstats")
    if buildstats_dir is not None:
        sources["buildstats"] = SourceStatus.OK
        build.buildstats_dir = os.path.relpath(buildstats_dir, build_dir)
        task_stats = artifacts.parse_buildstats_dir(buildstats_dir)
    else:
        sources["buildstats"] = (
            SourceStatus.ABSENT if not os.path.isdir(buildstats_root) else SourceStatus.UNREADABLE
        )
        task_stats = []

    in_flight_by_recipe: dict[str, list[artifacts.TaskStats]] = {}
    completed: list[artifacts.TaskStats] = []
    for t in task_stats:
        if t.in_flight:
            in_flight_by_recipe.setdefault(t.recipe, []).append(t)
        else:
            completed.append(t)

    build.workers = []
    for w in workers:
        # One direct child per concurrently-running task (R3.5/R3.6) --
        # each must be attributed on its own, not just the first one found.
        tasks: list[LiveTask] = []
        for fork in _direct_children(w.descendants, w.entry.pid):
            subtree = _subtree_pids(w.descendants, fork.pid)
            recipe_hint = None
            for descendant in w.descendants:
                if descendant.pid in subtree and descendant.cwd:
                    hint = _recipe_from_workdir_cwd(descendant.cwd)
                    if hint:
                        recipe_hint = hint
                        break

            candidates = in_flight_by_recipe.get(recipe_hint) if recipe_hint else None
            if candidates:
                matched = candidates.pop(0)
                tasks.append(LiveTask(recipe=matched.recipe, task=matched.task,
                                       pid=fork.pid, started_at=_iso(matched.started_at)))
            else:
                # A task is genuinely running here (fork.pid is real) even
                # when we can't pin down which recipe/task -- e.g.
                # buildstats disabled, or a race before its stats file
                # exists. Report presence rather than silently dropping it.
                tasks.append(LiveTask(recipe=recipe_hint, task=None, pid=fork.pid))

        build.workers.append(Worker(pid=w.entry.pid, cpu_pct=w.entry.cpu_avg_pct,
                                     rss_kb=w.entry.rss_kb, tasks=tasks))

    completed.sort(key=lambda t: t.ended_at or 0)
    build.recent_tasks = [
        RecentTask(recipe=t.recipe, task=t.task,
                   outcome=("ok" if t.status == "PASSED" else "failed" if t.status == "FAILED"
                            else "unknown"),
                   duration_s=t.elapsed_s)
        for t in completed[-RECENT_TASKS_LIMIT:]
    ]

    return build


def shared_resources(builds: list[Build]) -> list[SharedResource]:
    """Cross-build sstate/downloads sharing (R3.9). Public so multi-host
    merges (bbdash.remote) can recompute sharing across combined builds,
    not just within one collect() call."""
    groups: dict[tuple[str, str], list[str]] = {}
    for b in builds:
        for kind, path in (("sstate", b.config.sstate_dir), ("downloads", b.config.dl_dir)):
            if path:
                groups.setdefault((kind, path), []).append(b.build_dir)
    return [
        SharedResource(kind=kind, path=path, builds=sorted(dirs))
        for (kind, path), dirs in sorted(groups.items())
        if len(dirs) >= 2
    ]


def collect(
    roots: list[str],
    level: int = 1,
    *,
    proc_root: str = "/proc",
    now: float | None = None,
    hostname: str | None = None,
    tail_bytes: int = artifacts.DEFAULT_TAIL_BYTES,
    no_procfs: bool = False,
) -> Snapshot:
    """Collect a Snapshot of every build discovered under ``roots`` plus any
    build a live bitbake process resolves to, even outside those roots (R2).

    ``no_procfs=True`` (R4.1) skips the procfs scan entirely — every build's
    state derivation then falls back to its artifacts alone (no build ever
    reports as running/parsing/idle-server). Used by the CLI's
    ``--no-procfs`` flag for deterministic, sandboxable testing.
    """
    by_build_dir: dict[str, list[procscan.BitbakeProc]] = {}
    if not no_procfs:
        by_build_dir = procscan.scan(proc_root=proc_root, now=now).by_build_dir()

    build_dirs: set[str] = set()
    for root in roots:
        build_dirs.update(find_build_dirs(root))
    build_dirs.update(d for d in by_build_dir if d is not None)

    builds = [
        _collect_build(build_dir, by_build_dir.get(build_dir, []), level, tail_bytes)
        for build_dir in sorted(build_dirs)
    ]

    collected_at = (
        datetime.fromtimestamp(now, tz=timezone.utc) if now is not None
        else datetime.now(tz=timezone.utc)
    ).isoformat(timespec="seconds")

    return Snapshot(
        host=hostname or socket.gethostname(),
        collected_at=collected_at,
        builds=builds,
        shared=shared_resources(builds),
    )
