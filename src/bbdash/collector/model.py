"""Snapshot data model — the versioned contract for every bbdash interface.

The JSON form of :class:`Snapshot` is what ``--json``, the MCP tools, the SSH
transport, and the dashboard API all emit (specs/design.md "Snapshot schema").
Additive changes are allowed without a version bump; breaking changes must
bump ``SCHEMA_VERSION`` and update specs/design.md.

Degradation contract (R1.5): every field fed by an optional source is
nullable, and ``Build.sources`` records why data is missing
(``absent`` = feature not enabled or file legitimately gone,
``unreadable`` = permission or I/O error). Timestamps are ISO-8601 strings.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = 1


class BuildState(str, Enum):
    RUNNING = "running"
    PARSING = "parsing"
    IDLE_SERVER = "idle-server"
    FINISHED = "finished"
    FAILED = "failed"
    STALE_LOCK = "stale-lock"
    UNKNOWN = "unknown"


class SourceStatus(str, Enum):
    OK = "ok"
    ABSENT = "absent"
    UNREADABLE = "unreadable"


@dataclass
class ServerInfo:
    """The bitbake-server (cooker daemon) process."""

    pid: int
    started_at: str | None = None
    cpu_pct: float | None = None
    rss_kb: int | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ServerInfo:
        return cls(**d)


@dataclass
class LiveTask:
    """A task currently executing (multiconfig-qualified via ``mc``).

    ``recipe``/``task`` are nullable: bitbake forks one child process per
    concurrently-running task under a single persistent per-multiconfig
    worker (R3.5/R3.6), and every such fork represents a real in-progress
    task that must be reported (R1.5 degrade, don't drop) even when its
    exact recipe/task name can't be pinned down (buildstats disabled, a
    race before its stats file exists, or its cwd unreadable) — ``pid``
    alone still tells the caller a task is genuinely running there.
    """

    recipe: str | None
    task: str | None
    mc: str | None = None
    pid: int | None = None
    started_at: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LiveTask:
        return cls(**d)


@dataclass
class Worker:
    """A bitbake-worker process and the live tasks attributed to it."""

    pid: int
    cpu_pct: float | None = None
    rss_kb: int | None = None
    tasks: list[LiveTask] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Worker:
        d = dict(d)
        d["tasks"] = [LiveTask.from_dict(t) for t in d.get("tasks", [])]
        return cls(**d)


@dataclass
class RecentTask:
    """A recently completed or failed task, from buildstats."""

    recipe: str
    task: str
    outcome: str  # "ok" | "failed" | "unknown"
    mc: str | None = None
    duration_s: float | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecentTask:
        return cls(**d)


@dataclass
class Progress:
    current: int
    total: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Progress:
        return cls(**d)


@dataclass
class BuildConfig:
    """Best-effort ``conf/*.conf`` scrape (R3.7) — all fields optional."""

    machine: str | None = None
    distro: str | None = None
    bb_number_threads: str | None = None
    parallel_make: str | None = None
    tmpdir: str | None = None
    sstate_dir: str | None = None
    dl_dir: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BuildConfig:
        return cls(**d)


@dataclass
class Build:
    build_dir: str
    root: str | None = None
    host: str | None = None  # set by bbdash.remote when merging multi-host snapshots
    state: BuildState = BuildState.UNKNOWN
    state_evidence: list[str] = field(default_factory=list)
    server: ServerInfo | None = None
    targets: list[str] = field(default_factory=list)
    config: BuildConfig = field(default_factory=BuildConfig)
    sources: dict[str, SourceStatus] = field(default_factory=dict)
    progress: Progress | None = None
    workers: list[Worker] = field(default_factory=list)
    recent_tasks: list[RecentTask] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    buildstats_dir: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Build:
        d = dict(d)
        d["state"] = BuildState(d.get("state", BuildState.UNKNOWN))
        if d.get("server") is not None:
            d["server"] = ServerInfo.from_dict(d["server"])
        d["config"] = BuildConfig.from_dict(d.get("config", {}))
        d["sources"] = {k: SourceStatus(v) for k, v in d.get("sources", {}).items()}
        if d.get("progress") is not None:
            d["progress"] = Progress.from_dict(d["progress"])
        d["workers"] = [Worker.from_dict(w) for w in d.get("workers", [])]
        d["recent_tasks"] = [RecentTask.from_dict(t) for t in d.get("recent_tasks", [])]
        return cls(**d)


@dataclass
class SharedResource:
    """A resource (sstate cache, downloads dir) used by multiple builds (R3.9)."""

    kind: str  # "sstate" | "downloads"
    path: str
    builds: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SharedResource:
        return cls(**d)


@dataclass
class Snapshot:
    host: str
    collected_at: str
    builds: list[Build] = field(default_factory=list)
    shared: list[SharedResource] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        d = dict(d)
        version = d.get("schema_version", 0)
        if version > SCHEMA_VERSION:
            raise ValueError(
                f"snapshot schema_version {version} is newer than supported {SCHEMA_VERSION}"
            )
        d["builds"] = [Build.from_dict(b) for b in d.get("builds", [])]
        d["shared"] = [SharedResource.from_dict(s) for s in d.get("shared", [])]
        return cls(**d)

    @classmethod
    def from_json(cls, s: str) -> Snapshot:
        return cls.from_dict(json.loads(s))
