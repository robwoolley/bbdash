"""procscan tests against a fake /proc tree built in tmp_path.

The fake tree uses real procfs file formats (stat, comm, NUL-separated
cmdline, cwd symlink) so the scanner is exercised exactly as against /proc.
"""

from pathlib import Path

from bbdash.collector.procscan import scan
from proc_fixtures import BOOT_TIME, add_proc, make_proc_root

BUILD = "/work/sample-yocto/bitbake-builds/sample-yocto-sitl/build"
NOW = float(BOOT_TIME + 200)  # 100 s after our default starttime


def test_scan_classifies_and_resolves(tmp_path: Path) -> None:
    proc = make_proc_root(tmp_path)
    # Server: cwd elsewhere, but argv pins the build dir via lock/log paths.
    add_proc(proc, 100, "bitbake-server",
             ["python3", "/opt/bitbake/bin/bitbake-server", "decafbad", "3",
              f"{BUILD}/bitbake-cookerdaemon.log", f"{BUILD}/bitbake.lock",
              f"{BUILD}/bitbake.sock", "0", ""],
             cwd="/somewhere/else")
    # Worker with a task child and a grandchild compile job.
    add_proc(proc, 200, "bitbake-worker",
             ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
             ppid=100, cwd=BUILD)
    add_proc(proc, 201, "python3", ["python3", "task-exec"], ppid=200,
             cwd=f"{BUILD}/tmp/work/x86/sample-firmware/1.0/temp")
    add_proc(proc, 202, "cc1", ["cc1", "main.c"], ppid=201)
    # Client (knotty) in the build dir.
    add_proc(proc, 300, "bitbake",
             ["python3", "/opt/bitbake/bin/bitbake", "mc:machine-a:sample-firmware"],
             cwd=BUILD)
    # Noise that must be ignored.
    add_proc(proc, 400, "zsh", ["-zsh"], cwd="/home/user")

    result = scan(proc_root=str(proc), now=NOW)
    by_kind = {p.kind: p for p in result.bitbake}
    assert set(by_kind) == {"server", "worker", "client"}

    server = by_kind["server"]
    assert server.build_dir == BUILD
    assert server.build_dir_source == "cmdline"
    assert server.entry.rss_kb == 10240
    assert server.entry.started_at == "2026-07-25T17:21:40+00:00"  # BOOT_TIME+100 s
    assert server.entry.cpu_avg_pct == 5.0  # 5 s CPU over 100 s elapsed

    worker = by_kind["worker"]
    assert worker.build_dir == BUILD
    assert worker.build_dir_source == "cwd"
    assert [d.pid for d in worker.descendants] == [201, 202]

    client = by_kind["client"]
    assert client.build_dir == BUILD

    grouped = result.by_build_dir()
    assert {p.kind for p in grouped[BUILD]} == {"server", "worker", "client"}


def test_forked_per_task_worker_not_double_counted(tmp_path: Path) -> None:
    # Verified live: bitbake-worker forks a child per task that keeps
    # "bitbake-worker" in its cmdline (still classifies as "worker" via the
    # cmdline fallback) but renames its own comm to the recipe name. That
    # fork must not appear as a second top-level worker — its own
    # descendants (the task's shell/compiler processes) still belong to the
    # persistent worker's descendant list.
    proc = make_proc_root(tmp_path)
    add_proc(proc, 100, "bitbake-server", ["python3", "/opt/bitbake/bin/bitbake-server"])
    add_proc(proc, 200, "bitbake-worker",
              ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
              ppid=100, cwd=BUILD)
    add_proc(proc, 300, "sample-firmware-re",  # comm truncated to the recipe name
              ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
              ppid=200, cwd=BUILD)
    add_proc(proc, 301, "run.do_compile.300", ["/bin/sh", "run.do_compile.300"],
              ppid=300, cwd=f"{BUILD}/tmp/work/x86/sample-firmware/1.0/build")

    result = scan(proc_root=str(proc), now=NOW)
    workers = [p for p in result.bitbake if p.kind == "worker"]
    assert [w.entry.pid for w in workers] == [200]
    assert {d.pid for d in workers[0].descendants} == {300, 301}


def test_environ_fallback_and_missing_cwd(tmp_path: Path) -> None:
    proc = make_proc_root(tmp_path)
    add_proc(proc, 500, "bitbake", ["python3", "/opt/bitbake/bin/bitbake", "core-image-minimal"])
    (proc / "500" / "environ").write_bytes(
        f"HOME=/home/u\0BBPATH={BUILD}:/work/layers/meta\0".encode()
    )
    result = scan(proc_root=str(proc), now=NOW)
    (client,) = result.bitbake
    assert client.build_dir == BUILD
    assert client.build_dir_source == "environ"


def test_degrades_on_broken_entries(tmp_path: Path) -> None:
    proc = make_proc_root(tmp_path)
    add_proc(proc, 600, "bitbake", ["python3", "/opt/bitbake/bin/bitbake", "x"], cwd=BUILD)
    # A pid dir that "vanished": stat missing entirely.
    (proc / "601").mkdir()
    # Garbage stat that must not crash the scan.
    (proc / "602").mkdir()
    (proc / "602" / "stat").write_text("garbage\n")

    result = scan(proc_root=str(proc), now=NOW)
    assert [p.entry.pid for p in result.bitbake] == [600]


def test_empty_proc_root(tmp_path: Path) -> None:
    assert scan(proc_root=str(tmp_path / "nonexistent")).bitbake == []
