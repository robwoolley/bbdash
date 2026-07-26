"""Agentless SSH transport (R6): runs the single-file collector bundle
(bbdash.collector.bundle) on each configured remote host via
`ssh [opts] [user@]host python3 - ARGS`, piping the bundle in on stdin, and
merges the returned Snapshots with the local one. No daemon or bbdash
install is required on any remote host — only Python 3.10+ and SSH access.

Per R6.3, a failure on one host must never block results from the others:
`collect_hosts` always returns one HostResult per host, error or not, and
never raises for an individual host's SSH/parse failure.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from bbdash.collector.bundle import build_bundle
from bbdash.collector.model import Snapshot
from bbdash.config import DEFAULT_SSH_TIMEOUT_S, HostConfig

SSHRunner = Callable[[list[str], str, float], "subprocess.CompletedProcess[str]"]


@dataclass
class HostResult:
    host: HostConfig
    snapshot: Snapshot | None
    error: str | None = None


def default_ssh_runner(
    argv: list[str], input_text: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, input=input_text, capture_output=True, text=True, timeout=timeout
    )


def build_ssh_argv(host: HostConfig, *, level: int, no_procfs: bool) -> list[str]:
    target = f"{host.user}@{host.host}" if host.user else host.host
    remote_args = ["python3", "-", "--level", str(level)]
    for root in host.roots:
        remote_args += ["--root", root]
    if no_procfs:
        remote_args.append("--no-procfs")
    return ["ssh", *host.ssh_opts, target, *remote_args]


def collect_remote(
    host: HostConfig,
    *,
    level: int = 1,
    no_procfs: bool = False,
    timeout: float = DEFAULT_SSH_TIMEOUT_S,
    runner: SSHRunner = default_ssh_runner,
    bundle_text: str | None = None,
) -> HostResult:
    """Collect one remote host's Snapshot. Never raises: SSH failures,
    timeouts, non-zero exit, and unparseable output all become a HostResult
    with `.error` set and `.snapshot is None`."""
    argv = build_ssh_argv(host, level=level, no_procfs=no_procfs)
    text = bundle_text if bundle_text is not None else build_bundle()

    try:
        proc = runner(argv, text, timeout)
    except subprocess.TimeoutExpired:
        return HostResult(host, None, f"timed out after {timeout}s")
    except OSError as e:
        return HostResult(host, None, f"could not run ssh: {e}")

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        return HostResult(host, None, f"ssh exited {proc.returncode}: {stderr}"[:500])

    try:
        snap = Snapshot.from_json(proc.stdout)
    except (json.JSONDecodeError, ValueError, KeyError, TypeError) as e:
        return HostResult(host, None, f"could not parse remote output: {e}")

    # The remote bundle reports its own machine hostname, not the name this
    # host is configured under locally; stamp both the snapshot and every
    # build with the configured name so merged/filtered results are keyed
    # consistently with config.toml, not whatever `socket.gethostname()`
    # returns on the far end.
    snap.host = host.name
    for build in snap.builds:
        build.host = host.name
    return HostResult(host, snap, None)


def collect_hosts(
    hosts: list[HostConfig],
    *,
    level: int = 1,
    no_procfs: bool = False,
    timeout: float = DEFAULT_SSH_TIMEOUT_S,
    runner: SSHRunner = default_ssh_runner,
) -> list[HostResult]:
    """Fan out to every host in parallel (I/O-bound: SSH connect + remote
    collect + JSON transfer, not CPU work — threads are sufficient)."""
    if not hosts:
        return []
    bundle_text = build_bundle()  # built once, reused for every host
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        return list(
            pool.map(
                lambda h: collect_remote(
                    h, level=level, no_procfs=no_procfs, timeout=timeout,
                    runner=runner, bundle_text=bundle_text,
                ),
                hosts,
            )
        )


def merge_snapshots(snapshots: list[Snapshot]) -> Snapshot:
    """Combine multiple Snapshots (local + N remotes) into one. Every build
    is stamped with its origin host (any not already set — i.e. the local
    snapshot, which collect() never stamps on its own — gets that
    snapshot's own `host`). `shared` is recomputed across the combined build
    list, not just concatenated, so resource sharing between two hosts (an
    unusual but real case, e.g. a shared NFS-mounted sstate cache) is still
    detected."""
    from bbdash.collector import shared_resources  # avoid a hard import cycle at module load

    if not snapshots:
        raise ValueError("merge_snapshots requires at least one snapshot")

    all_builds = []
    for snap in snapshots:
        for b in snap.builds:
            if b.host is None:
                b.host = snap.host
            all_builds.append(b)

    primary = snapshots[0]
    return Snapshot(
        host=",".join(dict.fromkeys(s.host for s in snapshots)),
        collected_at=primary.collected_at,
        builds=all_builds,
        shared=shared_resources(all_builds),
        schema_version=primary.schema_version,
    )
