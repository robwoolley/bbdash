"""collector.collect() integration tests: discovery, state derivation,
degradation (sources map), shared-resource detection, and L2 worker/task
attribution. Builds small synthetic build-dir + fake-/proc trees per
scenario; never touches a real build directory or real /proc."""

import time
from pathlib import Path

from bbdash.collector import collect, find_build_dirs
from bbdash.collector.model import BuildState, SourceStatus
from proc_fixtures import add_proc, make_proc_root

NOW = 1785080000.0


def make_build_dir(root: Path, *config: str) -> Path:
    """A minimal build dir bitbake-setup layout: root/<config...>/build."""
    build_dir = root.joinpath(*config, "build")
    (build_dir / "conf").mkdir(parents=True)
    (build_dir / "conf" / "bblayers.conf").write_text("BBLAYERS = \" \"\n")
    return build_dir


def write_console_log(build_dir: Path, machine: str, content: str) -> None:
    d = build_dir / "tmp" / "log" / "cooker" / machine
    d.mkdir(parents=True)
    target = d / "20260726120000.log"
    target.write_text(content)
    (d / "console-latest.log").symlink_to(target.name)


def write_site_conf(build_dir: Path, sstate_dir: str, dl_dir: str) -> None:
    (build_dir / "conf" / "site.conf").write_text(
        f'DL_DIR ?= "{dl_dir}"\nSSTATE_DIR ?= "{sstate_dir}"\n'
    )


def add_server_proc(proc_root: Path, pid: int, build_dir: Path) -> None:
    add_proc(
        proc_root, pid, "bitbake-server",
        ["python3", "/opt/bitbake/bin/bitbake-server", "decafbad", "3",
         f"{build_dir}/bitbake-cookerdaemon.log", f"{build_dir}/bitbake.lock",
         f"{build_dir}/bitbake.sock", "0", ""],
    )


def add_worker_proc(
    proc_root: Path, pid: int, ppid: int, build_dir: Path, task_cwd: str | None = None
) -> None:
    add_proc(proc_root, pid, "bitbake-worker",
              ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
              ppid=ppid, cwd=str(build_dir))
    if task_cwd is not None:
        add_proc(proc_root, pid + 1, "python3", ["python3", "task-exec"], ppid=pid, cwd=task_cwd)


# --- state derivation --------------------------------------------------------


def test_running_build(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "bitbake-cookerdaemon.log").write_text(
        "200 09:49:08.485772 Running command ['buildTargets', "
        "['mc:machine-a:sample-firmware'], 'build']\n"
        "200 09:49:08.696540 Parsing started\n"
        "200 09:49:26.241079 Parsing completed\n"
    )
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)

    snap = collect([str(tmp_path)], level=1, proc_root=str(proc_root), now=NOW)
    (build,) = snap.builds
    assert build.state == BuildState.RUNNING
    assert build.targets == ["mc:machine-a:sample-firmware"]
    assert build.server.pid == 200
    assert "server-pid-alive" in build.state_evidence


def test_parsing_build(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "bitbake-cookerdaemon.log").write_text(
        "200 09:49:08.485772 Running command ['buildTargets', ['core-image-minimal'], 'build']\n"
        "200 09:49:08.696540 Parsing started\n"
    )
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].state == BuildState.PARSING


def test_idle_server_no_daemon_log(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].state == BuildState.IDLE_SERVER


def test_finished_build(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    write_console_log(
        build_dir, "qemux86-64",
        "NOTE: Tasks Summary: Attempted 2947 tasks of which 2144 didn't need "
        "to be rerun and all succeeded.\n",
    )
    proc_root = make_proc_root(tmp_path)  # no bitbake processes at all

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    (build,) = snap.builds
    assert build.state == BuildState.FINISHED


def test_failed_build_via_tasks_summary(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    write_console_log(
        build_dir, "qemux86-64",
        "NOTE: Tasks Summary: Attempted 2700 tasks of which 2694 didn't need "
        "to be rerun and 1 failed.\n",
    )
    proc_root = make_proc_root(tmp_path)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].state == BuildState.FAILED


def test_failed_build_via_error_no_summary(tmp_path: Path) -> None:
    # Mirrors a real observed case: parse-time failure ("Nothing PROVIDES")
    # never reaches a Tasks Summary line at all.
    build_dir = make_build_dir(tmp_path, "meta-sample-machine-qemuarm")
    write_console_log(build_dir, "machine-a", "ERROR: Nothing PROVIDES 'baremetal-helloworld'\n")
    proc_root = make_proc_root(tmp_path)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    (build,) = snap.builds
    assert build.state == BuildState.FAILED
    assert build.errors == ["ERROR: Nothing PROVIDES 'baremetal-helloworld'"]


def test_stale_lock(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "bitbake-src-checkout")
    (build_dir / "bitbake.lock").write_text("")
    proc_root = make_proc_root(tmp_path)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].state == BuildState.STALE_LOCK


def test_unknown_build_no_evidence_at_all(tmp_path: Path) -> None:
    # Matches a real build tree here: bitbake never got far enough to
    # create tmp/, so there's no console log and never was a lock.
    make_build_dir(tmp_path, "meta-sample-machine-qemuarm")
    proc_root = make_proc_root(tmp_path)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].state == BuildState.UNKNOWN


# --- discovery ----------------------------------------------------------


def test_find_build_dirs_nested_bitbake_setup_layout(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")
    make_build_dir(tmp_path, "meta-sample-machine-qemuarm")
    (tmp_path / ".sstate-cache" / "ab").mkdir(parents=True)  # must not be descended into
    (tmp_path / ".sstate-cache" / "ab" / "conf").mkdir()  # would look build-dir-ish if visited

    found = find_build_dirs(str(tmp_path))
    assert len(found) == 2
    assert all(f.endswith("/build") for f in found)


def test_find_build_dirs_root_is_itself_a_build_dir(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path)
    assert find_build_dirs(str(build_dir)) == [str(build_dir)]


def test_find_build_dirs_no_match(tmp_path: Path) -> None:
    (tmp_path / "not-a-build").mkdir()
    assert find_build_dirs(str(tmp_path)) == []


# --- sources / degradation (R1.5) -------------------------------------------


def test_l1_omits_buildstats_key(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    snap = collect([str(tmp_path)], level=1, proc_root=str(proc_root), now=NOW)
    assert "buildstats" not in snap.builds[0].sources
    assert snap.builds[0].sources["procfs"] == SourceStatus.OK


def test_l2_marks_missing_buildstats_absent(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].sources["buildstats"] == SourceStatus.ABSENT
    assert snap.builds[0].workers == []
    assert snap.builds[0].recent_tasks == []


def test_console_log_absent_when_no_tmp_dir(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].sources["console_log"] == SourceStatus.ABSENT


def test_cookerdaemon_log_absent_when_no_file(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    assert snap.builds[0].sources["cookerdaemon_log"] == SourceStatus.ABSENT


# --- shared resources (R3.9) -------------------------------------------------


def test_shared_sstate_and_downloads_detected(tmp_path: Path) -> None:
    shared_sstate = str(tmp_path / ".sstate-cache")
    shared_dl = str(tmp_path / ".bitbake-setup-downloads")
    b1 = make_build_dir(tmp_path, "sample-yocto-sitl")
    write_site_conf(b1, shared_sstate, shared_dl)
    b2 = make_build_dir(tmp_path, "meta-sample-machine-qemuarm")
    write_site_conf(b2, shared_sstate, shared_dl)
    b3 = make_build_dir(tmp_path, "unrelated-project")
    write_site_conf(b3, str(tmp_path / "other-sstate"), str(tmp_path / "other-dl"))
    proc_root = make_proc_root(tmp_path)

    snap = collect([str(tmp_path)], proc_root=str(proc_root), now=NOW)
    kinds = {s.kind: s for s in snap.shared}
    assert set(kinds["sstate"].builds) == {str(b1), str(b2)}
    assert set(kinds["downloads"].builds) == {str(b1), str(b2)}
    assert not any(str(b3) in s.builds for s in snap.shared)


# --- L2 worker/task attribution ----------------------------------------------


def test_worker_task_attribution_from_buildstats(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "bitbake-cookerdaemon.log").write_text(
        "200 09:49:08.485772 Running command ['buildTargets', "
        "['mc:machine-a:sample-firmware'], 'build']\n"
    )
    bstats = build_dir / "tmp" / "buildstats" / "20260726142204" / "sample-firmware-1.17.0-r0"
    bstats.mkdir(parents=True)
    (bstats / "do_compile").write_text(
        "Event: TaskStarted\nStarted: 1785079999.0\nsample-firmware-1.17.0-r0: do_compile\n"
    )
    (bstats / "do_patch").write_text(
        "Event: TaskStarted\nStarted: 1785079900.0\nsample-firmware-1.17.0-r0: do_patch\n"
        "Elapsed time: 1.0 seconds\nStatus: PASSED\nEnded: 1785079901.0\n"
    )

    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)
    task_cwd = f"{build_dir}/tmp/work/cortexm4hf-oe-eabi/sample-firmware/1.17.0/temp"
    add_worker_proc(proc_root, 300, 200, build_dir, task_cwd=task_cwd)

    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    assert len(snap.builds) == 1  # worker cwd symlink must not be walked as a second build dir
    (build,) = snap.builds
    assert build.sources["buildstats"] == SourceStatus.OK
    (worker,) = build.workers
    assert worker.pid == 300
    assert len(worker.tasks) == 1
    assert worker.tasks[0].task == "do_compile"
    assert build.recent_tasks[0].task == "do_patch"
    assert build.recent_tasks[0].outcome == "ok"
    assert build.recent_tasks[0].duration_s == 1.0


def test_worker_without_matching_recipe_has_no_tasks(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)
    add_worker_proc(proc_root, 300, 200, build_dir, task_cwd=None)

    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    assert len(snap.builds) == 1
    (worker,) = snap.builds[0].workers
    assert worker.tasks == []


def test_worker_with_two_concurrent_task_forks_attributes_both(tmp_path: Path) -> None:
    # BB_NUMBER_THREADS > 1 means a single persistent worker runs several
    # tasks concurrently, one per direct-child fork; both must show up, not
    # just the first one found.
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    bstats = build_dir / "tmp" / "buildstats" / "20260726142204"
    (bstats / "recipe-a-1.0-r0").mkdir(parents=True)
    ((bstats / "recipe-a-1.0-r0") / "do_compile").write_text(
        "Event: TaskStarted\nStarted: 1785079999.0\nrecipe-a-1.0-r0: do_compile\n"
    )
    (bstats / "recipe-b-2.0-r0").mkdir(parents=True)
    ((bstats / "recipe-b-2.0-r0") / "do_configure").write_text(
        "Event: TaskStarted\nStarted: 1785079990.0\nrecipe-b-2.0-r0: do_configure\n"
    )

    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)
    add_proc(proc_root, 300, "bitbake-worker",
             ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
             ppid=200, cwd=str(build_dir))
    add_proc(proc_root, 301, "python3", ["python3", "task-exec"], ppid=300,
             cwd=f"{build_dir}/tmp/work/x/recipe-a/1.0/temp")
    add_proc(proc_root, 302, "python3", ["python3", "task-exec"], ppid=300,
             cwd=f"{build_dir}/tmp/work/x/recipe-b/2.0/temp")

    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    (worker,) = snap.builds[0].workers
    assert worker.pid == 300
    assert len(worker.tasks) == 2
    by_pid = {t.pid: t for t in worker.tasks}
    assert by_pid[301].recipe == "recipe-a"
    assert by_pid[301].task == "do_compile"
    assert by_pid[302].recipe == "recipe-b"
    assert by_pid[302].task == "do_configure"


def test_worker_task_fork_without_recipe_hint_reported_not_dropped(tmp_path: Path) -> None:
    # A fork with no discoverable cwd (buildstats disabled, or a race before
    # its stats file exists) is still a real running task -- report presence
    # (pid set, recipe/task None) rather than silently dropping it (R1.5).
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)
    add_proc(proc_root, 300, "bitbake-worker",
             ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
             ppid=200, cwd=str(build_dir))
    add_proc(proc_root, 301, "python3", ["python3", "task-exec"], ppid=300, cwd=None)

    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    (worker,) = snap.builds[0].workers
    assert len(worker.tasks) == 1
    task = worker.tasks[0]
    assert task.pid == 301
    assert task.recipe is None
    assert task.task is None


def test_worker_task_fork_recipe_hint_found_via_nested_fakeroot_chain(tmp_path: Path) -> None:
    # Fakeroot/pseudo-wrapped tasks add extra bitbake-worker-cmdline levels
    # between the persistent worker and the process whose cwd actually
    # carries the recipe hint (verified on a real live build); the hint
    # search must walk the whole fork subtree, not just its direct process.
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    proc_root = make_proc_root(tmp_path)
    add_server_proc(proc_root, 200, build_dir)
    add_proc(proc_root, 300, "bitbake-worker",
             ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbad"],
             ppid=200, cwd=str(build_dir))
    add_proc(proc_root, 301, "bitbake-worker",
             ["python3", "/opt/bitbake/bin/bitbake-worker", "decafbadbeef"],
             ppid=300, cwd=None)
    add_proc(proc_root, 302, "python3", ["python3", "task-exec"], ppid=301,
             cwd=f"{build_dir}/tmp/work/x/recipe-c/1.0/temp")

    snap = collect([str(tmp_path)], level=2, proc_root=str(proc_root), now=NOW)
    (worker,) = snap.builds[0].workers
    assert worker.pid == 300
    assert len(worker.tasks) == 1
    task = worker.tasks[0]
    assert task.pid == 301  # attributed to the direct-child fork, not the grandchild
    assert task.recipe == "recipe-c"


def test_config_prefers_console_banner_machine_distro_over_conf(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "conf" / "auto.conf").write_text(
        'MACHINE ?= "conf-machine"\nDISTRO ?= "conf-distro"\n'
    )
    write_console_log(
        build_dir, "qemux86-64",
        "Build Configuration:\n"
        'MACHINE               = "banner-machine"\n'
        'DISTRO                = "banner-distro"\n'
        "\n",
    )

    snap = collect([str(tmp_path)], level=1, no_procfs=True, now=NOW)
    (build,) = snap.builds
    assert build.config.machine == "banner-machine"
    assert build.config.distro == "banner-distro"


def test_config_falls_back_to_conf_scrape_when_no_banner(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "conf" / "auto.conf").write_text('MACHINE ?= "conf-machine"\n')

    snap = collect([str(tmp_path)], level=1, no_procfs=True, now=NOW)
    (build,) = snap.builds
    assert build.config.machine == "conf-machine"


def test_config_tmpdir_defaults_to_build_dir_tmp_when_present_on_disk(tmp_path: Path) -> None:
    build_dir = make_build_dir(tmp_path, "sample-yocto-sitl")
    (build_dir / "tmp").mkdir()

    snap = collect([str(tmp_path)], level=1, no_procfs=True, now=NOW)
    (build,) = snap.builds
    assert build.config.tmpdir == str(build_dir / "tmp")


def test_config_tmpdir_stays_none_when_no_tmp_dir_exists(tmp_path: Path) -> None:
    make_build_dir(tmp_path, "sample-yocto-sitl")

    snap = collect([str(tmp_path)], level=1, no_procfs=True, now=NOW)
    (build,) = snap.builds
    assert build.config.tmpdir is None


# --- latency guard (R9.1: L1 < 200 ms) ---------------------------------------


def test_l1_collect_is_fast_over_several_builds(tmp_path: Path) -> None:
    for i in range(8):
        b = make_build_dir(tmp_path, f"project-{i}")
        write_console_log(b, "qemux86-64", "NOTE: Tasks Summary: Attempted 1 tasks of which "
                                            "0 didn't need to be rerun and all succeeded.\n")
    proc_root = make_proc_root(tmp_path)

    start = time.monotonic()
    snap = collect([str(tmp_path)], level=1, proc_root=str(proc_root), now=NOW)
    elapsed = time.monotonic() - start

    assert len(snap.builds) == 8
    assert elapsed < 0.5  # target is <200ms; generous margin to avoid CI flakiness
