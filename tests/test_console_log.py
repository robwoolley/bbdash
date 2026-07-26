"""console-latest.log parser tests, using formats verified against a live
BitBake build's console log (NOTE progress lines, Tasks Summary, ERROR
lines, multiconfig/virtual task-id prefixes). Fixtures are synthetic."""

from pathlib import Path

from bbdash.collector.artifacts import (
    find_console_logs,
    parse_all_console_logs,
    parse_console_log,
    parse_task_id,
)

CONSOLE_LOG = """\
NOTE: Running task 106 of 2947 (virtual:native:/x/openembedded-core/meta/recipes-devtools/python/python3-semantic-version_2.10.0.bb:do_fetch)
NOTE: Running task 107 of 2947 (/x/openembedded-core/meta/recipes-devtools/quilt/quilt-native_0.69.bb:do_patch)
WARNING: Task do_configure does not exist, invalidating this task will have no effect
NOTE: Running task 1002 of 2947 (mc:machine-a:/x/meta-sample/recipes-sample/sample-bootloader/sample-bootloader_1.17.0.bb:do_fetch)
ERROR: mc:machine-a:sample-firmware-1.17.0-r0 do_patch: QA Issue: Missing Upstream-Status in patch
ERROR: Task (mc:machine-a:/x/meta-sample/recipes-sample/sample-firmware/sample-firmware_1.17.0.bb:do_patch) failed with exit code '1'
NOTE: Tasks Summary: Attempted 2700 tasks of which 2694 didn't need to be rerun and 1 failed.
"""

SUCCESS_LOG = """\
NOTE: Running noexec task 2947 of 2947 (/x/meta-sample/recipes-sample/sample-autopilot/sample-autopilot_1.17.0.bb:do_build)
NOTE: Tasks Summary: Attempted 2947 tasks of which 2144 didn't need to be rerun and all succeeded.
"""


def test_parse_console_log(tmp_path: Path) -> None:
    p = tmp_path / "console-latest.log"
    p.write_text(CONSOLE_LOG)
    info = parse_console_log("qemux86-64", str(p))
    assert info.progress == (1002, 2947)
    assert info.last_taskid.endswith("sample-bootloader_1.17.0.bb:do_fetch")
    assert len(info.recent_errors) == 2
    assert info.tasks_summary.attempted == 2700
    assert info.tasks_summary.failed == 1


def test_parse_success_summary(tmp_path: Path) -> None:
    p = tmp_path / "console-latest.log"
    p.write_text(SUCCESS_LOG)
    info = parse_console_log("qemux86-64", str(p))
    assert info.progress == (2947, 2947)
    assert info.tasks_summary.failed == 0
    assert info.recent_errors == []


def test_recent_errors_capped(tmp_path: Path) -> None:
    lines = "".join(f"ERROR: failure number {i}\n" for i in range(30))
    p = tmp_path / "console-latest.log"
    p.write_text(lines)
    info = parse_console_log("qemux86-64", str(p))
    assert len(info.recent_errors) == 10
    assert info.recent_errors[0] == "ERROR: failure number 20"
    assert info.recent_errors[-1] == "ERROR: failure number 29"


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert parse_console_log("qemux86-64", str(tmp_path / "nope.log")) is None


# --- task id parsing -------------------------------------------------------


def test_parse_task_id_plain() -> None:
    t = parse_task_id("/x/meta/recipes/libtool/libtool-native_2.5.4.bb:do_create_package_spdx")
    assert t.recipe == "libtool-native"
    assert t.task == "do_create_package_spdx"
    assert t.mc is None and t.virtual is None


def test_parse_task_id_multiconfig() -> None:
    t = parse_task_id("mc:machine-a:/x/meta-sample/recipes-sample/sample-firmware_1.17.0.bb:do_patch")
    assert t.mc == "machine-a"
    assert t.recipe == "sample-firmware"
    assert t.task == "do_patch"


def test_parse_task_id_virtual_native() -> None:
    t = parse_task_id("virtual:native:/x/openembedded-core/meta/recipes/xz_5.8.2.bb:do_rm_work")
    assert t.virtual == "native"
    assert t.recipe == "xz"
    assert t.task == "do_rm_work"


def test_parse_task_id_no_version_suffix() -> None:
    # e.g. a recipe filename without a _<version> component
    t = parse_task_id("/x/meta/recipes/somepkg.bb:do_fetch")
    assert t.recipe == "somepkg"


def test_parse_task_id_malformed_returns_none() -> None:
    assert parse_task_id("not-a-task-id") is None


# --- discovery across tmp/log/cooker/<machine>/ ----------------------------


def make_build_dir(tmp_path: Path) -> Path:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    return build_dir


def test_find_console_logs_across_machine_dirs(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path)
    for machine in ("qemux86-64", "qemuarm"):
        d = build_dir / "tmp" / "log" / "cooker" / machine
        d.mkdir(parents=True)
        target = d / "20260726120000.log"
        target.write_text(SUCCESS_LOG)
        (d / "console-latest.log").symlink_to(target.name)

    found = find_console_logs(str(build_dir))
    assert {m for m, _ in found} == {"qemux86-64", "qemuarm"}

    logs = parse_all_console_logs(str(build_dir))
    assert len(logs) == 2
    assert all(log.tasks_summary is not None for log in logs)


def test_find_console_logs_dangling_symlink_skipped(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path)
    d = build_dir / "tmp" / "log" / "cooker" / "qemux86-64"
    d.mkdir(parents=True)
    (d / "console-latest.log").symlink_to("20260726999999.log")  # never created

    assert find_console_logs(str(build_dir)) == []


def test_no_tmp_directory_degrades_gracefully(tmp_path: Path) -> None:
    # Matches a real build tree here: bitbake failed during dependency
    # resolution before tmp/ was ever created.
    build_dir = make_build_dir(tmp_path)
    assert find_console_logs(str(build_dir)) == []
    assert parse_all_console_logs(str(build_dir)) == []
