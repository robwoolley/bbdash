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

from bbdash.collector import collect
from bbdash.collector.bundle import build_bundle
from bbdash.collector.model import Snapshot
from bbdash.config import DEFAULT_SSH_TIMEOUT_S, Config, HostConfig, load_config

SSHRunner = Callable[[list[str], str, float], "subprocess.CompletedProcess[str]"]


@dataclass
class HostResult:
    host: HostConfig
    snapshot: Snapshot | None
    error: str | None = None


def default_ssh_runner(
    argv: list[str], input_text: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    # encoding must be explicit: without it, text=True falls back to
    # locale.getpreferredencoding(), which on Windows is a codepage like
    # cp1252, not UTF-8. The bundle's source (comments/docstrings use
    # em dashes etc.) would get silently mis-encoded before ever reaching
    # ssh, and the remote python3 -- which assumes UTF-8 source per
    # PEP 3120 -- fails with a SyntaxError pointing at the corrupted byte.
    return subprocess.run(
        argv, input=input_text, capture_output=True, text=True, encoding="utf-8",
        timeout=timeout,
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


def _select_hosts(
    host_names: list[str] | None, all_hosts: bool, cfg: Config
) -> tuple[list[HostConfig], dict[str, str]]:
    if all_hosts:
        return cfg.hosts, {}
    if not host_names:
        return [], {}
    by_name = {h.name: h for h in cfg.hosts}
    selected = []
    errors = {}
    for name in host_names:
        h = by_name.get(name)
        if h is None:
            errors[name] = "not found in config.toml [[hosts]]"
        else:
            selected.append(h)
    return selected, errors


def collect_merged(
    roots: list[str],
    level: int = 1,
    *,
    no_procfs: bool = False,
    host_names: list[str] | None = None,
    all_hosts: bool = False,
    cfg: Config | None = None,
    runner: SSHRunner = default_ssh_runner,
) -> tuple[Snapshot, dict[str, str]]:
    """The one merge point shared by the CLI, MCP, and web interfaces:
    local collect() plus, if requested, every matching configured remote
    host, combined into one Snapshot.

    Returns (merged_snapshot, host_errors) — host_errors maps a requested
    host's name to why it's missing from the result (unreachable, timed
    out, bad output, or not found in config.toml); a failing host never
    raises or blocks the others' results (R6.3), it just isn't in either
    the snapshot or silently forgotten — it's named in host_errors instead.
    """
    cfg = cfg if cfg is not None else load_config()
    local_snap = collect(roots, level=level, no_procfs=no_procfs)

    targets, host_errors = _select_hosts(host_names, all_hosts, cfg)
    if not targets:
        return local_snap, host_errors

    results = collect_hosts(targets, level=level, no_procfs=no_procfs, timeout=cfg.ssh_timeout,
                             runner=runner)
    snapshots = [local_snap]
    for r in results:
        if r.error is not None:
            host_errors[r.host.name] = r.error
        else:
            snapshots.append(r.snapshot)
    return merge_snapshots(snapshots), host_errors
