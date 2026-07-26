from pathlib import Path

from bbdash.config import DEFAULT_INTERVAL_S, DEFAULT_SSH_TIMEOUT_S, Config, HostConfig, load_config


def test_missing_config_returns_defaults(tmp_path: Path) -> None:
    cfg = load_config(str(tmp_path / "nope.toml"))
    assert cfg == Config(roots=[], interval=DEFAULT_INTERVAL_S)


def test_loads_roots_and_interval(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('roots = ["/a/b", "/c/d"]\ninterval = 5\n')
    cfg = load_config(str(p))
    assert cfg.roots == ["/a/b", "/c/d"]
    assert cfg.interval == 5.0


def test_malformed_toml_returns_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("not valid [[[ toml")
    cfg = load_config(str(p))
    assert cfg == Config(roots=[], interval=DEFAULT_INTERVAL_S)


def test_wrong_types_fall_back_to_defaults(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('roots = "not-a-list"\ninterval = "not-a-number"\n')
    cfg = load_config(str(p))
    assert cfg.roots == []
    assert cfg.interval == DEFAULT_INTERVAL_S


def test_loads_hosts(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text(
        """
        ssh_timeout = 5

        [[hosts]]
        name = "buildbox"
        host = "buildbox.internal"
        user = "ci"
        roots = ["/srv/yocto/builds"]
        ssh_opts = ["-p", "2222"]

        [[hosts]]
        host = "192.168.1.50"
        """
    )
    cfg = load_config(str(p))
    assert cfg.ssh_timeout == 5.0
    assert len(cfg.hosts) == 2
    assert cfg.hosts[0] == HostConfig(
        name="buildbox", host="buildbox.internal", user="ci",
        roots=["/srv/yocto/builds"], ssh_opts=["-p", "2222"],
    )
    # name defaults to host when not given
    assert cfg.hosts[1] == HostConfig(name="192.168.1.50", host="192.168.1.50")


def test_hosts_missing_or_malformed_entries_skipped(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text(
        """
        [[hosts]]
        user = "ci"
        # no "host" key -- must be skipped, not crash

        [[hosts]]
        host = "ok-host"
        """
    )
    cfg = load_config(str(p))
    assert len(cfg.hosts) == 1
    assert cfg.hosts[0].host == "ok-host"


def test_no_hosts_defaults_to_empty(tmp_path: Path) -> None:
    cfg = load_config(str(tmp_path / "nope.toml"))
    assert cfg.hosts == []
    assert cfg.ssh_timeout == DEFAULT_SSH_TIMEOUT_S
