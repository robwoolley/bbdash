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


def test_serve_explicit_dir_passed_as_root(monkeypatch) -> None:
    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    captured = {}

    def fake_run(roots, **kwargs):
        captured["roots"] = roots
        raise KeyboardInterrupt

    monkeypatch.setattr("bbdash.web.run", fake_run)
    result = runner.invoke(app, ["--no-procfs", "serve", path])
    assert result.exit_code == 0
    assert captured["roots"] == [path]


def test_serve_default_dir_is_cwd(monkeypatch) -> None:
    from bbdash.config import Config

    captured = {}

    def fake_run(roots, **kwargs):
        captured["roots"] = roots
        raise KeyboardInterrupt

    monkeypatch.setattr("bbdash.cli.load_config", lambda: Config())
    monkeypatch.setattr("bbdash.web.run", fake_run)
    result = runner.invoke(app, ["--no-procfs", "serve"])
    assert result.exit_code == 0
    assert captured["roots"] == [os.getcwd()]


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


def test_inspect_no_build_dir_exits_2(tmp_path) -> None:
    result = runner.invoke(app, ["inspect", str(tmp_path), "--recipe", "x"])
    assert result.exit_code == 2


def test_inspect_bitbake_not_found_exits_1() -> None:
    # Real end-to-end path against a real fixture: no bitbake checkout
    # anywhere near it, so this exercises find_bitbake_dir's actual failure
    # mode rather than a mocked one.
    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "inspect", path, "--recipe", "sample-firmware"])
    assert result.exit_code == 1
    assert "could not locate a bitbake checkout" in result.stdout


def test_inspect_success(monkeypatch) -> None:
    import bbdash.cli as cli
    from bbdash.inspect import RecipeInfo

    info = RecipeInfo(recipe="busybox", file="/x/busybox_1.0.bb", pn="busybox", pv="1.0",
                       pr="r0", summary="Tiny utils", license="GPL-2.0",
                       depends=["glibc"], rdepends=["base-files"])
    monkeypatch.setattr(cli, "inspect_recipe", lambda *a, **k: info)

    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "inspect", path, "--recipe", "busybox"])
    assert result.exit_code == 0
    assert "busybox" in result.stdout
    assert "glibc" in result.stdout


def test_inspect_json_output(monkeypatch) -> None:
    import bbdash.cli as cli
    from bbdash.inspect import RecipeInfo

    info = RecipeInfo(recipe="busybox", depends=["glibc"])
    monkeypatch.setattr(cli, "inspect_recipe", lambda *a, **k: info)

    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(
        app, ["--no-procfs", "--json", "inspect", path, "--recipe", "busybox"]
    )
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["recipe"] == "busybox"
    assert doc["depends"] == ["glibc"]


def test_inspect_not_idle_exits_1_with_message(monkeypatch) -> None:
    import bbdash.cli as cli
    from bbdash.inspect import BuildNotIdleError

    def fake_inspect_recipe(*a, **k):
        raise BuildNotIdleError("some/build: bitbake.lock is present")

    monkeypatch.setattr(cli, "inspect_recipe", fake_inspect_recipe)

    path = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = runner.invoke(app, ["--no-procfs", "inspect", path, "--recipe", "busybox"])
    assert result.exit_code == 1
    assert "bitbake.lock is present" in result.stdout
