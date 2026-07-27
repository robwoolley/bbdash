"""Bundle tests. The critical property (R6.2): the bundle must run as a
completely standalone script — no bbdash install, no PYTHONPATH — and
produce the exact same Snapshot a direct collect() call would. Verified by
actually executing it in a fresh, isolated `python3 -I` subprocess via
stdin (the exact `ssh host python3 - ARGS < bundle` transport mechanism),
never by importing it into this test process."""

import json
import os
import subprocess
import sys

from bbdash.collector import collect
from bbdash.collector.bundle import build_bundle

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def test_bundle_compiles() -> None:
    compile(build_bundle(), "<bundle>", "exec")


def test_bundle_has_single_future_import() -> None:
    text = build_bundle()
    assert text.count("from __future__ import annotations") == 1


def test_bundle_has_no_relative_imports() -> None:
    text = build_bundle()
    assert "from . import" not in text
    assert "from .model import" not in text
    assert "from .artifacts import" not in text
    assert "from .procscan import" not in text


def run_bundle_standalone(args: list[str]) -> subprocess.CompletedProcess:
    """Execute the bundle exactly as `ssh host python3 - ARGS < bundle`
    would: fresh isolated interpreter, script fed via stdin, no bbdash
    package importable (-I disables the user site and any inherited
    PYTHONPATH)."""
    return subprocess.run(
        [sys.executable, "-I", "-", *args],
        input=build_bundle(),
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_bundle_runs_standalone_and_matches_direct_collect() -> None:
    target = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = run_bundle_standalone(["--root", target, "--level", "2", "--no-procfs"])
    assert result.returncode == 0, result.stderr

    bundled_snap = json.loads(result.stdout)
    direct_snap = json.loads(collect([target], level=2, no_procfs=True).to_json())
    # collected_at is a real wall-clock timestamp independently captured by
    # each process; comparing it is inherently flaky if the two calls
    # straddle a second boundary (the bundle's CLI has no --now override
    # like collect() itself does for tests). Compare everything else exactly.
    bundled_snap.pop("collected_at")
    direct_snap.pop("collected_at")
    assert bundled_snap == direct_snap


def test_bundle_l1_omits_buildstats_key() -> None:
    target = os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl")
    result = run_bundle_standalone(["--root", target, "--level", "1", "--no-procfs"])
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert "buildstats" not in doc["builds"][0]["sources"]


def test_bundle_no_root_defaults_to_cwd() -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-", "--no-procfs"],
        input=build_bundle(),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=os.path.join(FIXTURES_ROOT, "finished-sample-yocto-sitl"),
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert len(doc["builds"]) == 1
