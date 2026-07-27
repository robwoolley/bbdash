"""bbdash.remote tests. SSH is never actually invoked here — a fake runner
stands in for subprocess.run, since there's no reachable SSH host in this
environment (verified: `ssh localhost` refuses to connect). The fake runner
executes the real collector.bundle in-process against real fixtures via a
plain subprocess (python3, not ssh) so the JSON round-trip through
Snapshot.from_json is still exercised faithfully."""

from __future__ import annotations

import os
import subprocess
import sys

from bbdash.collector.bundle import build_bundle
from bbdash.collector.model import BuildState
from bbdash.config import Config, HostConfig
from bbdash.remote import (
    HostResult,
    build_ssh_argv,
    collect_hosts,
    collect_merged,
    collect_remote,
    default_ssh_runner,
    merge_snapshots,
)

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES_ROOT, name)


def test_default_ssh_runner_passes_explicit_utf8_encoding(monkeypatch) -> None:
    # Regression: on Windows, subprocess.run(..., text=True) without an
    # explicit encoding uses locale.getpreferredencoding() -- often a
    # single-byte codepage like cp1252, not UTF-8 -- to encode `input`.
    # The collector source (comments/docstrings) uses em dashes, which
    # cp1252 encodes to a single byte (0x97) that isn't valid as the start
    # of a UTF-8 sequence; the remote python3, which assumes UTF-8 source
    # per PEP 3120, failed with a SyntaxError pointing at that exact byte.
    #
    # This machine's own locale is already UTF-8, so actually running the
    # subprocess wouldn't fail either way -- the only way to pin down the
    # fix (rather than coincidentally pass regardless of it) is to capture
    # the exact kwargs subprocess.run was called with and check `encoding`
    # is explicit, not left to default.
    captured = {}

    def fake_run(*args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    default_ssh_runner(["ssh", "host"], "some text", timeout=10)
    assert captured.get("encoding") == "utf-8"


def test_default_ssh_runner_round_trips_bundle_with_em_dashes() -> None:
    # End-to-end confirmation on this machine's real UTF-8 locale: the
    # bundle text (which does contain em dashes -- this assertion would
    # itself fail if collector source ever stopped using them, meaning the
    # test would silently stop exercising the bug) survives an actual
    # subprocess round trip unchanged.
    bundle_text = build_bundle()
    assert "—" in bundle_text

    echo_stdin = [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"]
    result = default_ssh_runner(echo_stdin, bundle_text, timeout=30)
    assert result.returncode == 0
    assert result.stdout == bundle_text


def test_build_ssh_argv_with_user_and_opts() -> None:
    host = HostConfig(name="x", host="buildbox.internal", user="ci",
                       roots=["/srv/a", "/srv/b"], ssh_opts=["-p", "2222"])
    argv = build_ssh_argv(host, level=2, no_procfs=True)
    assert argv == [
        "ssh", "-p", "2222", "ci@buildbox.internal",
        "python3", "-", "--level", "2",
        "--root", "/srv/a", "--root", "/srv/b", "--no-procfs",
    ]


def test_build_ssh_argv_no_user() -> None:
    host = HostConfig(name="x", host="192.168.1.5")
    argv = build_ssh_argv(host, level=1, no_procfs=False)
    assert argv[:3] == ["ssh", "192.168.1.5", "python3"]


# --- fake runners -------------------------------------------------------


def _local_bundle_runner(argv, input_text, timeout):
    """Stands in for `ssh ... python3 - ARGS`: runs the given args (minus
    the ssh/host prefix) against a real python3 subprocess fed the actual
    bundle text, so this exercises the genuine standalone-bundle path."""
    remote_argv = argv[argv.index("python3"):]  # drop ["ssh", *opts, target]
    remote_argv[0] = sys.executable
    return subprocess.run(remote_argv, input=input_text, capture_output=True,
                           text=True, timeout=timeout)


def _failing_runner(argv, input_text, timeout):
    return subprocess.CompletedProcess(argv, returncode=255, stdout="", stderr="Permission denied")


def _timeout_runner(argv, input_text, timeout):
    raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)


def _garbage_output_runner(argv, input_text, timeout):
    return subprocess.CompletedProcess(argv, returncode=0, stdout="not json", stderr="")


def _missing_ssh_runner(argv, input_text, timeout):
    raise FileNotFoundError("ssh: command not found")


# --- collect_remote -------------------------------------------------------


def test_collect_remote_success() -> None:
    host = HostConfig(name="buildbox", host="unused", roots=[fixture("finished-sample-yocto-sitl")])
    result = collect_remote(host, level=1, no_procfs=True, runner=_local_bundle_runner)
    assert result.error is None
    assert result.snapshot is not None
    assert result.snapshot.host == "buildbox"  # stamped with configured name
    build = result.snapshot.builds[0]
    assert build.state == BuildState.FINISHED
    assert build.host == "buildbox"


def test_collect_remote_nonzero_exit() -> None:
    host = HostConfig(name="down", host="unreachable")
    result = collect_remote(host, runner=_failing_runner)
    assert result.snapshot is None
    assert "255" in result.error
    assert "Permission denied" in result.error


def test_collect_remote_timeout() -> None:
    host = HostConfig(name="slow", host="slow.example")
    result = collect_remote(host, timeout=5.0, runner=_timeout_runner)
    assert result.snapshot is None
    assert "timed out" in result.error


def test_collect_remote_unparseable_output() -> None:
    host = HostConfig(name="weird", host="weird.example")
    result = collect_remote(host, runner=_garbage_output_runner)
    assert result.snapshot is None
    assert "could not parse" in result.error


def test_collect_remote_ssh_not_found() -> None:
    host = HostConfig(name="x", host="x.example")
    result = collect_remote(host, runner=_missing_ssh_runner)
    assert result.snapshot is None
    assert "could not run ssh" in result.error


# --- collect_hosts (fan-out) ------------------------------------------------


def test_collect_hosts_partial_failure_does_not_block_others() -> None:
    good = HostConfig(name="good", host="unused", roots=[fixture("finished-sample-yocto-sitl")])
    bad = HostConfig(name="bad", host="unreachable")

    def flaky_runner(argv, input_text, timeout):
        # Route by target host embedded in argv (index 1 after ["ssh", target, ...]
        # once opts are empty) -- simpler: just fail every call whose remote
        # roots list is empty (that's "bad").
        if "--root" not in argv:
            return subprocess.CompletedProcess(argv, 255, "", "no route to host")
        return _local_bundle_runner(argv, input_text, timeout)

    results = collect_hosts([good, bad], level=1, no_procfs=True, runner=flaky_runner)
    by_name = {r.host.name: r for r in results}
    assert by_name["good"].error is None
    assert by_name["good"].snapshot is not None
    assert by_name["bad"].error is not None
    assert by_name["bad"].snapshot is None


def test_collect_hosts_empty_list() -> None:
    assert collect_hosts([]) == []


# --- merge_snapshots ---------------------------------------------------


def test_merge_snapshots_stamps_local_host_and_recomputes_shared() -> None:
    local_host = HostConfig(name="buildbox-a", host="unused",
                             roots=[fixture("finished-sample-yocto-sitl")])
    local_result = collect_remote(local_host, level=1, no_procfs=True,
                                   runner=_local_bundle_runner)
    remote_host = HostConfig(name="buildbox-b", host="unused",
                              roots=[fixture("stale-lock-bitbake-src-checkout")])
    remote_result = collect_remote(remote_host, level=1, no_procfs=True,
                                    runner=_local_bundle_runner)

    merged = merge_snapshots([local_result.snapshot, remote_result.snapshot])
    assert merged.host == "buildbox-a,buildbox-b"
    assert len(merged.builds) == 2
    hosts_by_build = {b.build_dir: b.host for b in merged.builds}
    assert hosts_by_build[fixture("finished-sample-yocto-sitl")] == "buildbox-a"
    assert hosts_by_build[fixture("stale-lock-bitbake-src-checkout")] == "buildbox-b"


def test_merge_snapshots_single() -> None:
    host = HostConfig(name="only", host="unused", roots=[fixture("finished-sample-yocto-sitl")])
    result = collect_remote(host, level=1, no_procfs=True, runner=_local_bundle_runner)
    merged = merge_snapshots([result.snapshot])
    assert merged.host == "only"
    assert len(merged.builds) == 1


def test_host_result_is_plain_dataclass() -> None:
    r = HostResult(host=HostConfig(name="x", host="x"), snapshot=None, error="boom")
    assert r.error == "boom"


# --- collect_merged (the shared CLI/MCP/web merge point) --------------------


def test_collect_merged_local_only_no_hosts_requested() -> None:
    snap, errors = collect_merged([fixture("finished-sample-yocto-sitl")], level=1, no_procfs=True)
    assert errors == {}
    assert len(snap.builds) == 1
    assert snap.builds[0].state == BuildState.FINISHED


def test_collect_merged_all_hosts() -> None:
    good_root = fixture("stale-lock-bitbake-src-checkout")
    good = HostConfig(name="good", host="unused", roots=[good_root])
    cfg = Config(hosts=[good])
    snap, errors = collect_merged(
        [fixture("finished-sample-yocto-sitl")], level=1, no_procfs=True,
        all_hosts=True, cfg=cfg, runner=_local_bundle_runner,
    )
    assert errors == {}
    states = {b.state for b in snap.builds}
    assert states == {BuildState.FINISHED, BuildState.STALE_LOCK}


def test_collect_merged_named_host_failure_reported_not_raised() -> None:
    bad = HostConfig(name="bad", host="unreachable")
    cfg = Config(hosts=[bad])
    snap, errors = collect_merged(
        [fixture("finished-sample-yocto-sitl")], level=1, no_procfs=True,
        host_names=["bad"], cfg=cfg, runner=_failing_runner,
    )
    assert errors == {"bad": "ssh exited 255: Permission denied"}
    assert len(snap.builds) == 1  # local result still present


def test_collect_merged_unknown_host_name() -> None:
    cfg = Config(hosts=[])
    snap, errors = collect_merged(
        [fixture("finished-sample-yocto-sitl")], level=1, no_procfs=True,
        host_names=["ghost"], cfg=cfg,
    )
    assert errors == {"ghost": "not found in config.toml [[hosts]]"}
    assert len(snap.builds) == 1
