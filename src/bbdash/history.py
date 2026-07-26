"""Shared buildstats-history computation (R4.4/R5.2 `build_history`), used by
both the CLI's `history` command and the MCP `build_history` tool so they
never drift.

Per-run duration is derived from the run's own task timestamps (first
Started to last Ended); per-run success/failure correlated against the
matching historical console log is not implemented (specs/design.md open
questions — the two use different clocks and matching them needs a
timestamp-proximity heuristic), so no outcome field is reported.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from bbdash.collector.artifacts import find_latest_buildstats_dir, parse_buildstats_dir


@dataclass
class HistoryRun:
    timestamp: str
    task_count: int
    duration_s: float | None
    is_latest: bool


def list_history(build_dir: str) -> list[HistoryRun]:
    """Every tmp/buildstats/<timestamp> run for build_dir, most recent first."""
    root = os.path.join(build_dir, "tmp", "buildstats")
    try:
        run_names = sorted(os.listdir(root), reverse=True)
    except OSError:
        return []

    latest_dir = find_latest_buildstats_dir(build_dir)
    latest_name = os.path.basename(latest_dir) if latest_dir else None

    runs = []
    for name in run_names:
        tasks = parse_buildstats_dir(os.path.join(root, name))
        started = [t.started_at for t in tasks if t.started_at is not None]
        ended = [t.ended_at for t in tasks if t.ended_at is not None]
        duration_s = (max(ended) - min(started)) if started and ended else None
        runs.append(HistoryRun(timestamp=name, task_count=len(tasks), duration_s=duration_s,
                                is_latest=(name == latest_name)))
    return runs
