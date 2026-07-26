"""Scenario tests against real recorded fixtures (tests/fixtures/*, captured
read-only via scripts/record-fixture.py from the two live build trees and
bitbake-src-checkout — see each fixture's README/tasks.md for provenance).

Unlike test_collector.py's synthetic scenarios, these replay genuine
on-disk artifacts, including a real cookerdaemon.log that doesn't match the
expected line format at all (stale-lock-bitbake-src-checkout). proc_root points
at an empty fake /proc (no bitbake processes) — none of these builds had a
live process when recorded, and tests must never scan the real /proc."""

import os
from pathlib import Path

from bbdash.collector import collect
from bbdash.collector.model import BuildState
from proc_fixtures import make_proc_root

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def collect_fixture(name: str, tmp_path: Path, level: int = 2):
    proc_root = make_proc_root(tmp_path)
    snap = collect([os.path.join(FIXTURES_ROOT, name)], level=level, proc_root=str(proc_root))
    assert len(snap.builds) == 1
    return snap.builds[0]


def test_finished_sample_yocto_sitl(tmp_path: Path) -> None:
    build = collect_fixture("finished-sample-yocto-sitl", tmp_path)
    assert build.state == BuildState.FINISHED
    assert build.targets == ["mc:machine-a:sample-firmware-renode"]
    assert build.progress.current == build.progress.total == 2717
    assert build.config.sstate_dir is not None
    assert len(build.recent_tasks) == 10  # capped by record-fixture.py's MAX_COMPLETED_TASKS
    assert all(t.outcome == "ok" for t in build.recent_tasks)


def test_unknown_no_tmp_dir(tmp_path: Path) -> None:
    # Real build tree where bitbake failed during dependency resolution
    # before tmp/ was ever created — no console log, no lock, no way to
    # tell success from failure. UNKNOWN is the honest answer.
    build = collect_fixture("unknown-no-tmp-dir", tmp_path)
    assert build.state == BuildState.UNKNOWN
    assert build.targets == ["baremetal-helloworld"]
    assert build.sources["console_log"].value == "absent"
    assert build.sources["buildstats"].value == "absent"


def test_stale_lock_bitbake_refactor(tmp_path: Path) -> None:
    # A lock file with no owning process, and a cookerdaemon.log that's
    # actually garbage (repeated shell errors from a broken venv, not real
    # bitbake protocol lines) — must degrade gracefully, not crash or
    # misread the garbage as a real command.
    build = collect_fixture("stale-lock-bitbake-src-checkout", tmp_path)
    assert build.state == BuildState.STALE_LOCK
    assert build.targets == []
    assert build.errors == []
