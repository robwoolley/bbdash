"""MCP stdio server exposing the passive collector as read-only tools (R5.2).

Every tool is a thin wrapper over the exact functions the CLI uses
(bbdash.collector.collect, bbdash.history.list_history, bounded log tails)
— no tool may mutate build state, and none of them touch bitbake.sock or a
live build's own state. Requires the optional `mcp` extra
(`uv sync --extra mcp` / `pip install bbdash[mcp]`); imported lazily by
`bbdash mcp` so the base CLI never pays for it.
"""

from __future__ import annotations

import dataclasses
import os

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from bbdash.collector import collect, find_enclosing_build_dir
from bbdash.collector.artifacts import DEFAULT_TAIL_BYTES, find_console_logs, read_tail
from bbdash.config import load_config
from bbdash.history import list_history
from bbdash.remote import collect_hosts, merge_snapshots

app = FastMCP(
    name="bbdash",
    instructions=(
        "Passive, read-only monitor for BitBake builds running on this machine. "
        "Every tool here only reads /proc and build-directory files — none of "
        "them connect to bitbake.sock or otherwise touch a build's state, so "
        "they're safe to call at any time, including against a currently-"
        "running build. Build states: running, parsing, idle-server, "
        "finished, failed, stale-lock, unknown — each result's "
        "'state_evidence' explains why that state was chosen."
    ),
)

_RO = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False
)


def _default_roots() -> list[str]:
    cfg = load_config()
    return cfg.roots or [os.getcwd()]


def _resolve_build_dir(build_dir: str) -> str | None:
    return find_enclosing_build_dir(build_dir)


@app.tool(annotations=_RO)
def list_builds(roots: list[str] | None = None, hosts: list[str] | None = None) -> dict:
    """List every BitBake build discovered on this machine, and optionally
    on other machines too (L1 overview).

    Scans the given build roots (a bitbake-setup-style tree containing many
    <config>/build directories, or a single build dir) plus any live bitbake
    process, and returns one summary per build: state, targets, progress,
    and which sstate-cache/downloads directories it shares with other
    builds. Cheap (<200ms target locally) — safe to call frequently.

    Args:
        roots: Build root directories to scan on this machine. Defaults to
            ~/.config/bbdash/config.toml's `roots`, then the current
            working directory.
        hosts: Names of configured remote hosts (config.toml [[hosts]]) to
            also query over SSH (agentless — nothing needs to be installed
            there), or the single-element list ["all"] to query every
            configured host. Omit for local-only. A host that fails to
            respond never blocks the others — see "host_errors" below.

    Returns:
        A Snapshot dict: {"schema_version", "host", "collected_at",
        "builds": [...], "shared": [...]}. Each build's "state" is one of
        running/parsing/idle-server/finished/failed/stale-lock/unknown, and
        (only when `hosts` was given) each build also carries a "host" field
        naming which machine it's on. If any requested host failed to
        respond or wasn't found in config.toml, the result also has
        "host_errors": {host_name: reason} — check it before assuming the
        result covers every host you asked for.
    """
    local_snap = collect(roots or _default_roots(), level=1)
    if not hosts:
        return local_snap.to_dict()

    cfg = load_config()
    configured = {h.name: h for h in cfg.hosts}
    if hosts == ["all"]:
        targets = cfg.hosts
        unknown: list[str] = []
    else:
        targets = [configured[n] for n in hosts if n in configured]
        unknown = [n for n in hosts if n not in configured]

    results = collect_hosts(targets, level=1, timeout=cfg.ssh_timeout)
    snapshots = [local_snap]
    host_errors = {name: "not found in config.toml [[hosts]]" for name in unknown}
    for r in results:
        if r.error is not None:
            host_errors[r.host.name] = r.error
        else:
            snapshots.append(r.snapshot)

    doc = merge_snapshots(snapshots).to_dict()
    if host_errors:
        doc["host_errors"] = host_errors
    return doc


@app.tool(annotations=_RO)
def build_status(build_dir: str) -> dict:
    """Detailed status for one BitBake build (L2: workers, live tasks, recent task history).

    Args:
        build_dir: Path to a build directory, or any directory inside one
            — the enclosing build directory is found automatically (like
            `git` finding a repo root).

    Returns:
        A single Build dict, or {"error": "..."} if no build directory was
        found at or above build_dir. "sources" lists which optional data
        sources (buildstats, console_log, cookerdaemon_log, conf) were
        consulted and whether each succeeded ("ok"), is legitimately absent
        ("absent" — e.g. buildstats not enabled), or failed to read
        ("unreadable"); a source with no entry there wasn't consulted at
        all, which is different from "absent".
    """
    target = _resolve_build_dir(build_dir)
    if target is None:
        return {"error": f"no build directory found at or above {build_dir!r}"}
    snap = collect([target], level=2)
    if not snap.builds:
        return {"error": f"no build directory found at or above {build_dir!r}"}
    return dataclasses.asdict(snap.builds[0])


@app.tool(annotations=_RO)
def list_tasks(build_dir: str) -> dict:
    """Currently-executing and recently completed/failed tasks for one build (L2).

    Args:
        build_dir: Path to a build directory, or any directory inside one.

    Returns:
        {"workers": [{"pid", "cpu_pct", "rss_kb",
                      "tasks": [{"recipe", "task", "mc", "pid", "started_at"}]}],
         "recent_tasks": [{"recipe", "task", "outcome", "mc", "duration_s"}]}
        or {"error": "..."}. A worker with an empty "tasks" list is a live
        bitbake-worker process not currently attributable to a specific
        task (e.g. idle, or buildstats disabled — see build_status's
        "sources" for why).
    """
    target = _resolve_build_dir(build_dir)
    if target is None:
        return {"error": f"no build directory found at or above {build_dir!r}"}
    snap = collect([target], level=2)
    if not snap.builds:
        return {"error": f"no build directory found at or above {build_dir!r}"}
    build = snap.builds[0]
    return {
        "workers": [dataclasses.asdict(w) for w in build.workers],
        "recent_tasks": [dataclasses.asdict(t) for t in build.recent_tasks],
    }


@app.tool(annotations=_RO)
def build_history(build_dir: str) -> dict:
    """Past buildstats runs for one build, most recent first (L3).

    Args:
        build_dir: Path to a build directory, or any directory inside one.

    Returns:
        {"runs": [{"timestamp", "task_count", "duration_s", "is_latest"}]}
        (empty list if buildstats was never enabled for this build) or
        {"error": "..."} if no build directory was found. Per-run success/
        failure isn't correlated against the historical console log yet, so
        there's no "outcome" field — infer only from task_count/duration if
        you need a rough signal.
    """
    target = _resolve_build_dir(build_dir)
    if target is None:
        return {"error": f"no build directory found at or above {build_dir!r}"}
    return {"runs": [dataclasses.asdict(r) for r in list_history(target)]}


@app.tool(annotations=_RO)
def tail_log(build_dir: str, log: str = "console", n: int = 200) -> dict:
    """Tail a build's log file — a bounded read, never the whole file.

    Args:
        build_dir: Path to a build directory, or any directory inside one.
        log: "console" (tmp/log/cooker/<machine>/console-latest.log — the
            most recently modified machine directory if more than one) or
            "cookerdaemon" (bitbake-cookerdaemon.log, the cooker server's
            own command/lifecycle log — accumulates across every
            invocation for the life of the build directory).
        n: Max lines to return from the end of the tail.

    Returns:
        {"path": "...", "lines": [...]} or {"error": "..."}.
    """
    target = _resolve_build_dir(build_dir)
    if target is None:
        return {"error": f"no build directory found at or above {build_dir!r}"}

    if log == "cookerdaemon":
        path = os.path.join(target, "bitbake-cookerdaemon.log")
    elif log == "console":
        logs = find_console_logs(target)
        if not logs:
            return {"error": "no console log found for this build"}
        path = max(logs, key=lambda machine_and_path: os.path.getmtime(machine_and_path[1]))[1]
    else:
        return {"error": f"unknown log kind {log!r}; expected 'console' or 'cookerdaemon'"}

    text = read_tail(path, DEFAULT_TAIL_BYTES)
    if text is None:
        return {"error": f"could not read {path}"}
    return {"path": path, "lines": text.splitlines()[-n:]}


def run() -> None:
    app.run(transport="stdio")


if __name__ == "__main__":
    run()
