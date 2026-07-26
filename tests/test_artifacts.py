"""artifacts.py tests against synthetic logs mirroring real bbdash-observed
formats (bitbake-cookerdaemon.log), never real build directories."""

from pathlib import Path

from bbdash.collector.artifacts import (
    DEFAULT_TAIL_BYTES,
    parse_cookerdaemon_log,
    read_tail,
)

SESSION_1 = """\
100 09:48:00.100000 Running command ['buildTargets', ['mc:machine-a:sample-firmware'], 'build']
100 09:48:26.200000 Parsing started
100 09:48:41.300000 Parsing completed
100 09:49:00.400000 Exiting (socket: True)
"""

SESSION_2_RUNNING = """\
200 09:49:08.485772 Running command ['buildTargets', ['mc:machine-a:baremetal-helloworld'], 'build']
200 09:49:08.696540 Parsing started
200 09:49:26.241079 Parsing completed
"""


def write(tmp_path: Path, content: str) -> str:
    p = tmp_path / "bitbake-cookerdaemon.log"
    p.write_text(content)
    return str(p)


def test_finished_session(tmp_path: Path) -> None:
    path = write(tmp_path, SESSION_1)
    info = parse_cookerdaemon_log(path)
    assert info is not None
    assert info.last_command.command == "buildTargets"
    assert info.last_command.targets == ["mc:machine-a:sample-firmware"]
    assert info.last_command.task == "build"
    assert info.last_command.pid == 100
    assert info.parsing_state == "completed"
    assert info.exited_after_last_command is True


def test_running_session_no_exit(tmp_path: Path) -> None:
    path = write(tmp_path, SESSION_1 + SESSION_2_RUNNING)
    info = parse_cookerdaemon_log(path)
    assert info.last_command.targets == ["mc:machine-a:baremetal-helloworld"]
    assert info.parsing_state == "completed"
    assert info.exited_after_last_command is False  # SESSION_2 never exited


def test_lifecycle_events_before_first_command_ignored(tmp_path: Path) -> None:
    # A stray "Exiting" line from a previous, now-truncated-out session must
    # not be attributed to the current session's command.
    content = "50 09:00:00.000000 Exiting (socket: True)\n" + SESSION_2_RUNNING
    info = parse_cookerdaemon_log(write(tmp_path, content))
    assert info.exited_after_last_command is False


def test_buildfile_command_recognized(tmp_path: Path) -> None:
    content = "300 10:00:00.000000 Running command ['buildFile', '/x/y/recipe.bb', 'build']\n"
    info = parse_cookerdaemon_log(write(tmp_path, content))
    assert info.last_command.command == "buildFile"
    assert info.last_command.targets == ["/x/y/recipe.bb"]


def test_malformed_and_non_command_lines_tolerated(tmp_path: Path) -> None:
    content = "not a valid line at all\n" + SESSION_1 + "garbage\x00mid-file\n"
    info = parse_cookerdaemon_log(write(tmp_path, content))
    assert info is not None
    assert info.last_command.command == "buildTargets"


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert parse_cookerdaemon_log(str(tmp_path / "nope.log")) is None


def test_tail_window_bounds_large_file_and_drops_partial_line(tmp_path: Path) -> None:
    # Build a file bigger than the tail window; the wanted session must sit
    # entirely within the last tail_bytes so it is still found, and any line
    # straddling the cut point must be dropped rather than mis-parsed.
    filler_line = "9 00:00:00.000000 " + ("x" * 200) + "\n"
    filler = filler_line * ((DEFAULT_TAIL_BYTES // len(filler_line)) + 50)
    path = write(tmp_path, filler + SESSION_1)
    text_size = (tmp_path / "bitbake-cookerdaemon.log").stat().st_size
    assert text_size > DEFAULT_TAIL_BYTES

    info = parse_cookerdaemon_log(path)
    assert info.last_command.targets == ["mc:machine-a:sample-firmware"]

    raw_tail = read_tail(path, DEFAULT_TAIL_BYTES)
    assert not raw_tail.startswith("x")  # partial first line dropped
    assert len(raw_tail.encode()) <= DEFAULT_TAIL_BYTES


def test_read_tail_small_file_returns_whole_file(tmp_path: Path) -> None:
    path = write(tmp_path, SESSION_1)
    assert read_tail(path, DEFAULT_TAIL_BYTES) == SESSION_1
