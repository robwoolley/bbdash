import json

import pytest

from bbdash.collector.model import (
    SCHEMA_VERSION,
    Build,
    BuildConfig,
    BuildState,
    LiveTask,
    Progress,
    RecentTask,
    ServerInfo,
    SharedResource,
    Snapshot,
    SourceStatus,
    Worker,
)


def full_snapshot() -> Snapshot:
    return Snapshot(
        host="buildhost",
        collected_at="2026-07-26T09:49:00-07:00",
        builds=[
            Build(
                build_dir="/proj/sample-yocto/bitbake-builds/sample-yocto-sitl/build",
                root="sample-yocto-sitl",
                state=BuildState.RUNNING,
                state_evidence=["server-pid-alive", "console-task-note<30s"],
                server=ServerInfo(pid=292830, started_at="2026-07-26T09:48:00-07:00",
                                  cpu_pct=12.0, rss_kb=524288),
                targets=["mc:machine-a:sample-firmware"],
                config=BuildConfig(
                    machine="qemux86-64",
                    bb_number_threads="8",
                    sstate_dir="/proj/sample-yocto/bitbake-builds/.sstate-cache",
                    dl_dir="/proj/sample-yocto/bitbake-builds/.bitbake-setup-downloads",
                ),
                sources={
                    "procfs": SourceStatus.OK,
                    "cookerdaemon_log": SourceStatus.OK,
                    "console_log": SourceStatus.OK,
                    "buildstats": SourceStatus.ABSENT,
                    "conf": SourceStatus.OK,
                },
                progress=Progress(current=512, total=2041),
                workers=[
                    Worker(
                        pid=292901,
                        cpu_pct=95.0,
                        tasks=[LiveTask(recipe="sample-firmware", task="do_compile",
                                        mc="machine-a", pid=293001,
                                        started_at="2026-07-26T09:48:30-07:00")],
                    )
                ],
                recent_tasks=[RecentTask(recipe="acl-native", task="do_configure",
                                         outcome="ok", duration_s=12.3)],
                errors=[],
                buildstats_dir="tmp/buildstats/20260726134405",
            ),
            # Minimal build: everything optional absent (degradation contract)
            Build(build_dir="/proj/other/build"),
        ],
        shared=[
            SharedResource(kind="sstate",
                           path="/proj/sample-yocto/bitbake-builds/.sstate-cache",
                           builds=["/proj/sample-yocto/bitbake-builds/sample-yocto-sitl/build"]),
        ],
    )


def test_round_trip() -> None:
    snap = full_snapshot()
    assert Snapshot.from_json(snap.to_json()) == snap


def test_json_is_plain_data() -> None:
    doc = json.loads(full_snapshot().to_json(indent=2))
    assert doc["schema_version"] == SCHEMA_VERSION
    assert doc["builds"][0]["state"] == "running"
    assert doc["builds"][0]["sources"]["buildstats"] == "absent"
    assert doc["builds"][1]["server"] is None


def test_minimal_build_defaults() -> None:
    b = Build(build_dir="/x/build")
    assert b.state is BuildState.UNKNOWN
    assert b.workers == [] and b.errors == [] and b.progress is None


def test_newer_schema_rejected() -> None:
    doc = full_snapshot().to_dict()
    doc["schema_version"] = SCHEMA_VERSION + 1
    with pytest.raises(ValueError, match="newer than supported"):
        Snapshot.from_dict(doc)
