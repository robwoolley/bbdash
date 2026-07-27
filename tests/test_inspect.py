"""ensure_idle tests: the safety gate every M5 inspect entry point must
pass through first. Uses the same real recorded fixtures and fake-/proc
helpers as the rest of the suite -- never a real build dir, never real
/proc."""

import os

import pytest

from bbdash.inspect import BuildNotIdleError, ensure_idle
from proc_fixtures import add_proc, make_proc_root

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES_ROOT, name)


def test_finished_build_is_idle(tmp_path) -> None:
    proc_root = make_proc_root(tmp_path)
    ensure_idle(fixture("finished-sample-yocto-sitl"), proc_root=str(proc_root))  # no raise


def test_unknown_state_build_is_idle(tmp_path) -> None:
    proc_root = make_proc_root(tmp_path)
    ensure_idle(fixture("unknown-no-tmp-dir"), proc_root=str(proc_root))  # no raise


def test_stale_lock_file_refused_even_with_no_live_process(tmp_path) -> None:
    # Real recorded fixture: a genuine bitbake.lock with no owning process
    # (see tests/fixtures/stale-lock-bitbake-src-checkout/README.md). The
    # guard must not trust that it's actually stale.
    proc_root = make_proc_root(tmp_path)
    with pytest.raises(BuildNotIdleError, match="bitbake.lock is present"):
        ensure_idle(fixture("stale-lock-bitbake-src-checkout"), proc_root=str(proc_root))


def test_live_server_process_refused(tmp_path) -> None:
    build_dir = tmp_path / "build"
    (build_dir / "conf").mkdir(parents=True)
    (build_dir / "conf" / "bblayers.conf").write_text("BBLAYERS = \" \"\n")

    proc_root = make_proc_root(tmp_path)
    add_proc(
        proc_root, 4242, "bitbake-server",
        ["python3", "/opt/bitbake/bin/bitbake-server", "decafbad", "3",
         f"{build_dir}/bitbake-cookerdaemon.log", f"{build_dir}/bitbake.lock",
         f"{build_dir}/bitbake.sock", "0", ""],
    )

    with pytest.raises(BuildNotIdleError, match="pid 4242"):
        ensure_idle(str(build_dir), proc_root=str(proc_root))


def test_live_process_with_no_lock_file_still_refused(tmp_path) -> None:
    # A live server whose lock file the guard hasn't (yet) seen for
    # whatever reason must still be caught via the process check alone.
    build_dir = tmp_path / "build"
    (build_dir / "conf").mkdir(parents=True)
    (build_dir / "conf" / "bblayers.conf").write_text("BBLAYERS = \" \"\n")
    assert not (build_dir / "bitbake.lock").exists()

    proc_root = make_proc_root(tmp_path)
    add_proc(
        proc_root, 555, "bitbake-server",
        ["python3", "/opt/bitbake/bin/bitbake-server", "decafbad", "3",
         f"{build_dir}/bitbake-cookerdaemon.log", f"{build_dir}/bitbake.lock",
         f"{build_dir}/bitbake.sock", "0", ""],
    )
    with pytest.raises(BuildNotIdleError, match="live bitbake-server process"):
        ensure_idle(str(build_dir), proc_root=str(proc_root))


def test_ensure_idle_has_no_way_to_skip_the_process_scan() -> None:
    # Deliberate API-shape check: a safety gate must not offer a boolean
    # that silently disables the live-process check (unlike collect()
    # itself, which legitimately needs --no-procfs for deterministic CLI
    # testing elsewhere).
    import inspect as pyinspect

    params = pyinspect.signature(ensure_idle).parameters
    assert "no_procfs" not in params
