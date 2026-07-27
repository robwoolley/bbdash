"""CLI tests via typer's CliRunner (in-process, no subprocess/signal
concerns). Points at the real recorded fixtures with --no-procfs so results
are deterministic regardless of what's live on the test machine."""

import json
import os
import sys

from typer.testing import CliRunner

from bbdash.cli import app

runner = CliRunner()
FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def fx(*names: str) -> list[str]:
    args = []
    for name in names:
        args += ["--root", os.path.join(FIXTURES_ROOT, name)]
    return args


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "bbdash" in result.stdout


def test_list_finds_all_real_fixtures() -> None:
    roots = fx(
        "finished-sample-yocto-sitl", "unknown-no-tmp-dir", "stale-lock-bitbake-src-checkout"
    )
    result = runner.invoke(app, ["--no-procfs", *roots, "list"])
    assert result.exit_code == 0
    assert "finished" in result.stdout
    assert "unknown" in result.stdout
    assert "stale-lock" in result.stdout


def test_list_json_matches_snapshot_schema() -> None:
    roots = fx("finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "--json", *roots, "list"])
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["schema_version"] == 1
    assert doc["builds"][0]["state"] == "finished"


def test_list_all_hosts_merges_and_warns_on_failure(monkeypatch) -> None:
    import bbdash.remote as remote
    from bbdash.config import Config, HostConfig
    from bbdash.remote import HostResult

    bad_host = HostConfig(name="bad", host="unused")
    monkeypatch.setattr(remote, "load_config", lambda: Config(hosts=[bad_host]))
    monkeypatch.setattr(
        remote, "collect_hosts",
        lambda targets, level, no_procfs, timeout, runner: [
            HostResult(host=bad_host, snapshot=None, error="connection refused")
        ],
    )

    result = runner.invoke(
        app, ["--no-procfs", *fx("finished-sample-yocto-sitl"), "--all-hosts", "list"]
    )
    assert result.exit_code == 0
    assert "connection refused" in result.stderr
    assert "finished" in result.stdout


def test_list_unknown_host_name_warns(monkeypatch) -> None:
    import bbdash.remote as remote
    from bbdash.config import Config

    monkeypatch.setattr(remote, "load_config", lambda: Config())
    result = runner.invoke(
        app, ["--no-procfs", *fx("finished-sample-yocto-sitl"), "--host", "nope", "list"]
    )
    assert result.exit_code == 0
    assert "not found in config.toml" in result.stderr


def test_list_no_builds_exits_2(tmp_path) -> None:
    result = runner.invoke(app, ["--no-procfs", "--root", str(tmp_path), "list"])
    assert result.exit_code == 2


def test_status_explicit_dir() -> None:
    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "status", path])
    assert result.exit_code == 0
    assert "finished" in result.stdout
    assert "sample-firmware-renode" in result.stdout


def test_status_json() -> None:
    path = os.path.join(FIXTURES_ROOT, "stale-lock-bitbake-src-checkout")
    result = runner.invoke(app, ["--no-procfs", "--json", "status", path])
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["builds"][0]["state"] == "stale-lock"


def test_status_ambiguous_dir_exits_1() -> None:
    result = runner.invoke(app, ["--no-procfs", "status", FIXTURES_ROOT])
    assert result.exit_code == 1
    assert "3 builds found" in result.stdout


def test_status_no_build_exits_2(tmp_path) -> None:
    result = runner.invoke(app, ["--no-procfs", "status", str(tmp_path)])
    assert result.exit_code == 2


def test_history_finished_build() -> None:
    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "history", path])
    assert result.exit_code == 0
    assert "20260726153551" in result.stdout


def test_history_no_buildstats_exits_2() -> None:
    path = os.path.join(FIXTURES_ROOT, "stale-lock-bitbake-src-checkout")
    result = runner.invoke(app, ["--no-procfs", "history", path])
    assert result.exit_code == 2


def test_serve_missing_extra_shows_literal_install_hint(monkeypatch) -> None:
    # Regression: rich's Console.print() treats a literal "[web]" as an
    # (unrecognized) markup tag and silently drops it -- the real message
    # was rendering as "pip install bbdash." with no hint of which extra
    # was missing at all. Force the same ImportError path a genuinely
    # missing 'web' extra would hit (setting a sys.modules entry to None
    # makes the next `import` of it raise ImportError, a documented idiom).
    monkeypatch.setitem(sys.modules, "bbdash.web", None)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "bbdash[web]" in result.stdout


def test_mcp_missing_extra_shows_literal_install_hint(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "bbdash.mcp_server", None)
    result = runner.invoke(app, ["mcp"])
    assert result.exit_code == 1
    assert "bbdash[mcp]" in result.stdout
