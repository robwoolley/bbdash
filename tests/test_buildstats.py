"""buildstats parser tests. Fixture content mirrors the exact format
(including trailing spaces after header values) verified against a live
BitBake build's tmp/buildstats/ tree — never a copy of the real files."""

from pathlib import Path

from bbdash.collector.artifacts import (
    find_latest_buildstats_dir,
    parse_buildstats_dir,
    parse_reduced_proc_stat,
    parse_task_stats_file,
)

COMPLETED_TASK = """\
Event: TaskStarted
Started: 1785075778.48
sample-firmware-1.17.0-r0: do_patch
Elapsed time: 0.06 seconds
utime: 7
stime: 2
IO rchar: 450467
rusage ru_utime: 0.07778399999999999
Status: PASSED
Ended: 1785075778.54
"""

FAILED_TASK = """\
Event: TaskStarted
Started: 1785075780.00
sample-firmware-1.17.0-r0: do_configure
Elapsed time: 1.23 seconds
Status: FAILED
Ended: 1785075781.23
"""

IN_FLIGHT_TASK = """\
Event: TaskStarted
Started: 1785075900.00
sample-firmware-1.17.0-r0: do_compile
"""

SETSCENE_TASK = """\
Event: TaskStarted
Started: 1785075736.79
libffi-native-3.5.2-r0: do_populate_sysroot_setscene
Elapsed time: 0.09 seconds
Status: PASSED
Ended: 1785075736.88
"""


def write(p: Path, content: str) -> str:
    p.write_text(content)
    return str(p)


def recipe_file(tmp_path: Path, build_id: str, task_filename: str) -> Path:
    """Identity now comes from the path, so fixtures need a properly-named
    recipe directory rather than dropping the task file loose in tmp_path."""
    d = tmp_path / build_id
    d.mkdir(exist_ok=True)
    return d / task_filename


def test_parse_completed_task(tmp_path: Path) -> None:
    p = recipe_file(tmp_path, "sample-firmware-1.17.0-r0", "do_patch")
    stats = parse_task_stats_file(write(p, COMPLETED_TASK))
    assert stats.build_id == "sample-firmware-1.17.0-r0"
    assert stats.recipe == "sample-firmware"
    assert stats.task == "do_patch"
    assert stats.started_at == 1785075778.48
    assert stats.ended_at == 1785075778.54
    assert stats.status == "PASSED"
    assert stats.elapsed_s == 0.06
    assert stats.in_flight is False


def test_parse_failed_task(tmp_path: Path) -> None:
    p = recipe_file(tmp_path, "sample-firmware-1.17.0-r0", "do_configure")
    stats = parse_task_stats_file(write(p, FAILED_TASK))
    assert stats.status == "FAILED"
    assert stats.in_flight is False


def test_parse_in_flight_task(tmp_path: Path) -> None:
    p = recipe_file(tmp_path, "sample-firmware-1.17.0-r0", "do_compile")
    stats = parse_task_stats_file(write(p, IN_FLIGHT_TASK))
    assert stats.started_at == 1785075900.00
    assert stats.ended_at is None
    assert stats.status is None
    assert stats.in_flight is True


def test_setscene_task_recipe_name(tmp_path: Path) -> None:
    p = recipe_file(tmp_path, "libffi-native-3.5.2-r0", "do_populate_sysroot_setscene")
    stats = parse_task_stats_file(write(p, SETSCENE_TASK))
    assert stats.recipe == "libffi-native"
    assert stats.build_id == "libffi-native-3.5.2-r0"


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert parse_task_stats_file(str(tmp_path / "do_missing")) is None


def test_non_task_filename_returns_none(tmp_path: Path) -> None:
    # Identity comes from the path (dir=build_id, filename=task), so a file
    # not named do_* can never be a task stats file regardless of content.
    assert parse_task_stats_file(write(tmp_path / "junk", "Started: 1.0\n")) is None


def test_just_started_task_is_in_flight(tmp_path: Path) -> None:
    # Verified live against a real running build: bitbake writes this file
    # incrementally, not atomically. Right after a task starts, the file has
    # only these two lines — no "<build_id>: <task>" line yet. Identity must
    # still resolve from the path so this in-flight task isn't dropped.
    recipe_dir = tmp_path / "sample-firmware-renode-1.17.0-r0"
    recipe_dir.mkdir()
    stats = parse_task_stats_file(
        write(recipe_dir / "do_compile", "Event: TaskStarted \nStarted: 1785080229.45 \n")
    )
    assert stats.build_id == "sample-firmware-renode-1.17.0-r0"
    assert stats.recipe == "sample-firmware-renode"
    assert stats.task == "do_compile"
    assert stats.started_at == 1785080229.45
    assert stats.in_flight is True


def test_empty_file_is_in_flight_with_unknown_start(tmp_path: Path) -> None:
    # The instant before bitbake flushes even the first line.
    recipe_dir = tmp_path / "sample-firmware-1.17.0-r0"
    recipe_dir.mkdir()
    stats = parse_task_stats_file(write(recipe_dir / "do_fetch", ""))
    assert stats.task == "do_fetch"
    assert stats.started_at is None
    assert stats.in_flight is True


# --- directory-level parsing -------------------------------------------------


def make_buildstats_dir(tmp_path: Path) -> Path:
    d = tmp_path / "tmp" / "buildstats" / "20260726142204"
    d.mkdir(parents=True)
    return d


def test_parse_buildstats_dir(tmp_path: Path) -> None:
    d = make_buildstats_dir(tmp_path)
    recipe_dir = d / "sample-firmware-1.17.0-r0"
    recipe_dir.mkdir()
    write(recipe_dir / "do_patch", COMPLETED_TASK)
    write(recipe_dir / "do_configure", FAILED_TASK)
    write(recipe_dir / "do_compile", IN_FLIGHT_TASK)
    other = d / "libffi-native-3.5.2-r0"
    other.mkdir()
    write(other / "do_populate_sysroot_setscene", SETSCENE_TASK)

    # Non-recipe, non-task entries that must be ignored.
    (d / "build_stats").write_text("Host Info: x\n")
    (d / "reduced_proc_stat.log").write_text("1 2 3\n")
    pressure = d / "reduced_proc_pressure"
    pressure.mkdir()
    (pressure / "cpu.log").write_text("1785075729\n1 2 3 4\n")

    tasks = parse_buildstats_dir(str(d))
    assert len(tasks) == 4
    in_flight = [t for t in tasks if t.in_flight]
    assert [t.task for t in in_flight] == ["do_compile"]
    assert {t.recipe for t in tasks} == {"sample-firmware", "libffi-native"}


def test_parse_buildstats_dir_missing(tmp_path: Path) -> None:
    assert parse_buildstats_dir(str(tmp_path / "nope")) == []


def test_find_latest_buildstats_dir(tmp_path: Path) -> None:
    root = tmp_path / "tmp" / "buildstats"
    for ts in ("20260725110000", "20260726142204", "20260726093000"):
        (root / ts).mkdir(parents=True)
    latest = find_latest_buildstats_dir(str(tmp_path))
    assert latest == str(root / "20260726142204")


def test_find_latest_buildstats_dir_missing_tmp(tmp_path: Path) -> None:
    # Matches a real build tree here: bitbake never got far enough to
    # create tmp/ at all.
    assert find_latest_buildstats_dir(str(tmp_path)) is None


# --- reduced_proc_stat.log ---------------------------------------------------

PROC_STAT_LOG = (
    "1785075729\n"
    "0.739240506329114 0.16582278481012658 0.03164556962025317\n"
    "\n"
    "1785075730\n"
    "0.7087011349306431 0.244640605296343 0.02395964691046658\n"
    "\n"
)


def test_parse_reduced_proc_stat(tmp_path: Path) -> None:
    samples = parse_reduced_proc_stat(write(tmp_path / "reduced_proc_stat.log", PROC_STAT_LOG))
    assert len(samples) == 2
    assert samples[0].timestamp == 1785075729
    assert samples[0].user == 0.739240506329114
    assert samples[1].iowait == 0.02395964691046658


def test_parse_reduced_proc_stat_missing_file(tmp_path: Path) -> None:
    assert parse_reduced_proc_stat(str(tmp_path / "nope.log")) == []


def test_parse_reduced_proc_stat_truncated_leading_fragment(tmp_path: Path) -> None:
    # Simulate a tail read landing mid-record: a lone values line with no
    # preceding timestamp must be skipped, not mis-paired with the next ts.
    content = "0.1 0.2 0.3\n\n1785075730\n0.7 0.2 0.1\n\n"
    samples = parse_reduced_proc_stat(write(tmp_path / "s.log", content))
    assert len(samples) == 1
    assert samples[0].timestamp == 1785075730
