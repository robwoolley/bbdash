"""Passive /proc scanner: find bitbake processes and their build directories.

Reads only procfs (stdlib-only, R1/R6.2). Every read tolerates processes
vanishing mid-scan and permission errors (other users' builds are reported
with reduced detail). No filesystem access outside ``proc_root``: build-dir
candidates are derived from process facts alone and cross-checked later by
the collector against build-directory artifacts.

Classification (verified against bitbake ≥ 2.0 behavior):

- **server**: cmdline runs ``bin/bitbake-server``; its argv includes the
  ``bitbake.lock`` and ``bitbake-cookerdaemon.log`` paths, which pin the
  build directory precisely even when cwd does not.
- **worker**: cmdline runs ``bin/bitbake-worker``; cwd is the build dir.
  Task executor processes (and their compile jobs) are its descendants.
- **client**: cmdline runs ``bin/bitbake`` (knotty et al.); cwd is normally
  the build dir because oe-init-build-env leaves the shell there.

``cpu_avg_pct`` is average CPU since process start (utime+stime over
elapsed), not an instantaneous sample — good enough for a passive one-shot
scan; ``watch`` can derive instantaneous load by diffing snapshots.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class ProcEntry:
    """Facts about one process, read from /proc/<pid>."""

    pid: int
    ppid: int
    comm: str
    cmdline: list[str]
    cwd: str | None = None
    rss_kb: int | None = None
    started_at: str | None = None  # ISO-8601 UTC
    cpu_avg_pct: float | None = None


@dataclass
class BitbakeProc:
    kind: str  # "server" | "worker" | "client"
    entry: ProcEntry
    build_dir: str | None = None
    build_dir_source: str | None = None  # "cmdline" | "cwd" | "environ"
    descendants: list[ProcEntry] = field(default_factory=list)


@dataclass
class ProcScanResult:
    bitbake: list[BitbakeProc] = field(default_factory=list)

    def by_build_dir(self) -> dict[str | None, list[BitbakeProc]]:
        grouped: dict[str | None, list[BitbakeProc]] = {}
        for proc in self.bitbake:
            grouped.setdefault(proc.build_dir, []).append(proc)
        return grouped


_KINDS = {"bitbake-server": "server", "bitbake-worker": "worker", "bitbake": "client"}


def _read(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def _read_cmdline(proc_root: str, pid: int) -> list[str]:
    raw = _read(f"{proc_root}/{pid}/cmdline")
    if not raw:
        return []
    return [a for a in raw.split("\0") if a]


def _classify(cmdline: list[str], comm: str) -> str | None:
    # comm is truncated to 15 chars and bitbake sets process titles, so check
    # it first; fall back to script basenames in argv (python3 /…/bin/bitbake).
    if comm in _KINDS:
        return _KINDS[comm]
    for arg in cmdline[:3]:
        kind = _KINDS.get(os.path.basename(arg))
        if kind is not None:
            return kind
    return None


def _parse_stat(stat: str) -> tuple[int, float, int] | None:
    """Return (ppid, cpu_seconds, starttime_ticks) from /proc/<pid>/stat."""
    # comm in stat is parenthesized and may contain spaces; split after it.
    rparen = stat.rfind(")")
    if rparen < 0:
        return None
    fields = stat[rparen + 1 :].split()
    try:
        ppid = int(fields[1])
        tck = os.sysconf("SC_CLK_TCK")
        cpu_seconds = (int(fields[11]) + int(fields[12])) / tck
        starttime = int(fields[19])
        return ppid, cpu_seconds, starttime
    except (IndexError, ValueError):
        return None


def _read_rss_kb(proc_root: str, pid: int) -> int | None:
    status = _read(f"{proc_root}/{pid}/status")
    if status is None:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None


def _read_boot_time(proc_root: str) -> int | None:
    stat = _read(f"{proc_root}/stat")
    if stat is None:
        return None
    for line in stat.splitlines():
        if line.startswith("btime "):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _build_dir_from_cmdline(cmdline: list[str]) -> str | None:
    # bitbake-server argv carries build-dir file paths:
    #   bitbake-server decafbad <fd> <cookerdaemon.log> <bitbake.lock> <sock> …
    for arg in cmdline:
        base = os.path.basename(arg)
        if base in ("bitbake.lock", "bitbake.sock", "bitbake-cookerdaemon.log"):
            parent = os.path.dirname(arg)
            if parent:
                return parent
    return None


def _build_dir_from_environ(proc_root: str, pid: int) -> str | None:
    raw = _read(f"{proc_root}/{pid}/environ")  # unreadable for other users
    if raw is None:
        return None
    for item in raw.split("\0"):
        if item.startswith("BBPATH="):
            first = item[len("BBPATH=") :].split(":")[0]
            return first or None
    return None


def _make_entry(
    proc_root: str, pid: int, comm: str, cmdline: list[str], boot_time: int | None, now: float
) -> ProcEntry | None:
    stat = _read(f"{proc_root}/{pid}/stat")
    parsed = _parse_stat(stat) if stat else None
    if parsed is None:
        return None
    ppid, cpu_seconds, starttime_ticks = parsed

    started_at = None
    cpu_avg_pct = None
    if boot_time is not None:
        start_epoch = boot_time + starttime_ticks / os.sysconf("SC_CLK_TCK")
        started_at = datetime.fromtimestamp(start_epoch, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        elapsed = now - start_epoch
        if elapsed > 0:
            cpu_avg_pct = round(100.0 * cpu_seconds / elapsed, 1)

    try:
        cwd = os.readlink(f"{proc_root}/{pid}/cwd")
    except OSError:
        cwd = None

    return ProcEntry(
        pid=pid,
        ppid=ppid,
        comm=comm,
        cmdline=cmdline,
        cwd=cwd,
        rss_kb=_read_rss_kb(proc_root, pid),
        started_at=started_at,
        cpu_avg_pct=cpu_avg_pct,
    )


def scan(proc_root: str = "/proc", now: float | None = None) -> ProcScanResult:
    """Scan procfs for bitbake processes; never raises on racy/denied reads."""
    if now is None:
        now = datetime.now(tz=timezone.utc).timestamp()
    boot_time = _read_boot_time(proc_root)

    try:
        pids = sorted(int(name) for name in os.listdir(proc_root) if name.isdigit())
    except OSError:
        return ProcScanResult()

    # Pass 1: classify every pid cheaply (comm + cmdline); remember ppids of
    # everything so worker descendants can be resolved in pass 2.
    ppid_of: dict[int, int] = {}
    interesting: list[tuple[int, str, str, list[str]]] = []  # (pid, kind, comm, cmdline)
    for pid in pids:
        stat = _read(f"{proc_root}/{pid}/stat")
        parsed = _parse_stat(stat) if stat else None
        if parsed is None:
            continue
        ppid_of[pid] = parsed[0]
        comm = (_read(f"{proc_root}/{pid}/comm") or "").strip()
        cmdline = _read_cmdline(proc_root, pid)
        kind = _classify(cmdline, comm)
        if kind is not None:
            interesting.append((pid, kind, comm, cmdline))

    children_of: dict[int, list[int]] = {}
    for pid, ppid in ppid_of.items():
        children_of.setdefault(ppid, []).append(pid)

    # BitBake's persistent worker forks a child per task; that child keeps
    # "bitbake-worker" in its cmdline (so it still classifies as "worker")
    # but renames its own process title (comm) to the recipe name — verified
    # live on a running build. Without this filter every in-progress task
    # would double the reported worker count: once for the persistent worker
    # slot, once for its transient per-task fork. The fork's own descendants
    # (the task's shell/compiler processes) are still captured, via the DFS
    # below, as descendants of the persistent worker.
    worker_pids = {pid for pid, kind, _, _ in interesting if kind == "worker"}

    def _has_worker_ancestor(pid: int) -> bool:
        seen: set[int] = set()
        current = ppid_of.get(pid)
        while current is not None and current not in seen:
            if current in worker_pids:
                return True
            seen.add(current)
            current = ppid_of.get(current)
        return False

    result = ProcScanResult()
    for pid, kind, comm, cmdline in interesting:
        if kind == "worker" and _has_worker_ancestor(pid):
            continue
        entry = _make_entry(proc_root, pid, comm, cmdline, boot_time, now)
        if entry is None:  # vanished mid-scan
            continue

        build_dir = _build_dir_from_cmdline(cmdline)
        source = "cmdline" if build_dir else None
        if build_dir is None and entry.cwd is not None:
            build_dir, source = entry.cwd, "cwd"
        if build_dir is None:
            build_dir = _build_dir_from_environ(proc_root, pid)
            source = "environ" if build_dir else None

        proc = BitbakeProc(kind=kind, entry=entry, build_dir=build_dir, build_dir_source=source)

        if kind == "worker":
            stack = list(children_of.get(pid, []))
            while stack:
                child_pid = stack.pop()
                stack.extend(children_of.get(child_pid, []))
                child_comm = (_read(f"{proc_root}/{child_pid}/comm") or "").strip()
                child = _make_entry(
                    proc_root, child_pid, child_comm,
                    _read_cmdline(proc_root, child_pid), boot_time, now,
                )
                if child is not None:
                    proc.descendants.append(child)
            proc.descendants.sort(key=lambda e: e.pid)

        result.bitbake.append(proc)
    return result
