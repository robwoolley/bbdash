from pathlib import Path

from bbdash.config import DEFAULT_INTERVAL_S, Config, load_config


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
