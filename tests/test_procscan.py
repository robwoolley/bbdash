"""procscan tests against a fake /proc tree built in tmp_path.

The fake tree uses real procfs file formats (stat, comm, NUL-separated
cmdline, cwd symlink) so the scanner is exercised exactly as against /proc.
"""

from pathlib import Path

from bbdash.collector.procscan import scan

BOOT_TIME = 1_785_000_000
TCK = 100  # os.sysconf("SC_CLK_TCK") on the test hosts we care about


def add_proc(
    proc_root: Path,
    pid: int,
    comm: str,
    cmdline: list[str],
    ppid: int = 1,
    cwd: str | None = None,
    cpu_ticks: int = 500,
    starttime_ticks: int = 100 * TCK,
    rss_kb: int = 10240,
) -> None:
    d = proc_root / str(pid)
    d.mkdir(parents=True)
    (d / "comm").write_text(comm + "\n")
    (d / "cmdline").write_bytes("\0".join(cmdline).encode() + b"\0")
    stat_fields = ["S", str(ppid)] + ["0"] * 9  # state, ppid, fields 5-13
    stat_fields += [str(cpu_ticks), "0"]  # utime, stime
    stat_fields += ["0"] * 6 + [str(starttime_ticks)]  # fields 16-21, starttime
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(stat_fields) + "\n")
    (d / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss_kb} kB\n")
    if cwd is not None:
        (d / "cwd").symlink_to(cwd)


def make_proc_root(tmp_path: Path) -> Path:
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "stat").write_text(f"cpu 1 2 3 4\nbtime {BOOT_TIME}\n")
    return proc_root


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
