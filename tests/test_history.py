import os
from pathlib import Path

from bbdash.history import list_history

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def test_list_history_real_fixture() -> None:
    runs = list_history(os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl"))
    assert len(runs) == 1
    run = runs[0]
    assert run.timestamp == "20260726153551"
    assert run.task_count == 10
    assert run.duration_s is not None
    assert run.is_latest is True


def test_list_history_no_buildstats_dir(tmp_path: Path) -> None:
    assert list_history(str(tmp_path)) == []


def test_list_history_marks_latest(tmp_path: Path) -> None:
    root = tmp_path / "tmp" / "buildstats"
    for ts in ("20260101000000", "20260102000000"):
        (root / ts).mkdir(parents=True)
    runs = list_history(str(tmp_path))
    assert [r.timestamp for r in runs] == ["20260102000000", "20260101000000"]
    assert runs[0].is_latest is True
    assert runs[1].is_latest is False
