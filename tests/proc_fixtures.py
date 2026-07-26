"""Shared helpers for building a fake /proc tree in tests, using real procfs
file formats (stat, comm, NUL-separated cmdline, cwd symlink)."""

from pathlib import Path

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
