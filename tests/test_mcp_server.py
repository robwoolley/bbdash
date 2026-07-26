"""MCP tool tests: call the underlying functions directly (FastMCP wraps
them but the plain Python functions are what matter for behavior) against
the real recorded fixtures. No stdio transport involved."""

import os

import pytest

mcp = pytest.importorskip("bbdash.mcp_server", reason="requires the 'mcp' extra")

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES_ROOT, name)


def test_tools_are_read_only_annotated() -> None:
    for tool in mcp.app._tool_manager.list_tools():
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False


def test_list_builds_returns_snapshot() -> None:
    doc = mcp.list_builds(roots=[FIXTURES_ROOT])
    assert doc["schema_version"] == 1
    states = {b["build_dir"]: b["state"] for b in doc["builds"]}
    assert states[fixture("finished-sample-yocto-sitl")] == "finished"
    assert states[fixture("stale-lock-bitbake-src-checkout")] == "stale-lock"


def test_list_builds_no_hosts_omits_host_errors() -> None:
    doc = mcp.list_builds(roots=[fixture("finished-sample-yocto-sitl")])
    assert "host_errors" not in doc


def test_list_builds_with_hosts_merges_and_reports_errors(monkeypatch) -> None:
    import bbdash.remote as remote
    from bbdash.config import Config, HostConfig
    from bbdash.remote import HostResult

    good_host = HostConfig(name="good", host="unused")
    bad_host = HostConfig(name="bad", host="unused")
    fake_cfg = Config(hosts=[good_host, bad_host])
    monkeypatch.setattr(remote, "load_config", lambda: fake_cfg)

    def fake_collect_hosts(targets, level, no_procfs, timeout, runner):
        good_snap = mcp.collect([fixture("stale-lock-bitbake-src-checkout")], level=1)
        good_snap.host = "good"
        for b in good_snap.builds:
            b.host = "good"
        return [
            HostResult(host=good_host, snapshot=good_snap, error=None),
            HostResult(host=bad_host, snapshot=None, error="connection refused"),
        ]

    monkeypatch.setattr(remote, "collect_hosts", fake_collect_hosts)

    doc = mcp.list_builds(roots=[fixture("finished-sample-yocto-sitl")], hosts=["all"])
    assert doc["host_errors"] == {"bad": "connection refused"}
    hosts_by_build = {b["build_dir"]: b["host"] for b in doc["builds"]}
    # local build's host isn't stamped by collect() itself; merge_snapshots
    # fills it in from the local Snapshot's own host (this machine's name).
    assert hosts_by_build[fixture("finished-sample-yocto-sitl")] is not None
    assert hosts_by_build[fixture("stale-lock-bitbake-src-checkout")] == "good"


def test_list_builds_unknown_host_name_reported(monkeypatch) -> None:
    import bbdash.remote as remote
    from bbdash.config import Config

    monkeypatch.setattr(remote, "load_config", lambda: Config(hosts=[]))

    doc = mcp.list_builds(roots=[fixture("finished-sample-yocto-sitl")], hosts=["nonexistent"])
    assert doc["host_errors"] == {"nonexistent": "not found in config.toml [[hosts]]"}


def test_build_status_finished() -> None:
    doc = mcp.build_status(fixture("finished-sample-yocto-sitl"))
    assert doc["state"] == "finished"
    assert doc["targets"] == ["mc:machine-a:sample-firmware-renode"]
    assert doc["progress"]["current"] == 2717


def test_build_status_no_build_found(tmp_path) -> None:
    doc = mcp.build_status(str(tmp_path))
    assert "error" in doc


def test_list_tasks_recent_tasks() -> None:
    doc = mcp.list_tasks(fixture("finished-sample-yocto-sitl"))
    assert doc["workers"] == []
    assert len(doc["recent_tasks"]) == 10
    assert all(t["outcome"] == "ok" for t in doc["recent_tasks"])


def test_list_tasks_no_build_found(tmp_path) -> None:
    doc = mcp.list_tasks(str(tmp_path))
    assert "error" in doc


def test_build_history() -> None:
    doc = mcp.build_history(fixture("finished-sample-yocto-sitl"))
    assert len(doc["runs"]) == 1
    assert doc["runs"][0]["is_latest"] is True


def test_build_history_no_build_found(tmp_path) -> None:
    doc = mcp.build_history(str(tmp_path))
    assert "error" in doc


def test_tail_log_console() -> None:
    doc = mcp.tail_log(fixture("finished-sample-yocto-sitl"), log="console", n=5)
    assert doc["path"].endswith("console-latest.log")
    assert len(doc["lines"]) <= 5
    assert any("Tasks Summary" in line for line in doc["lines"])


def test_tail_log_cookerdaemon() -> None:
    doc = mcp.tail_log(fixture("stale-lock-bitbake-src-checkout"), log="cookerdaemon", n=3)
    assert doc["path"].endswith("bitbake-cookerdaemon.log")
    assert len(doc["lines"]) <= 3


def test_tail_log_no_console_log_found() -> None:
    doc = mcp.tail_log(fixture("unknown-no-tmp-dir"), log="console")
    assert "error" in doc


def test_tail_log_unknown_kind() -> None:
    doc = mcp.tail_log(fixture("finished-sample-yocto-sitl"), log="bogus")
    assert "error" in doc


def test_tail_log_no_build_found(tmp_path) -> None:
    doc = mcp.tail_log(str(tmp_path))
    assert "error" in doc
