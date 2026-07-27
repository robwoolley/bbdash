#!/usr/bin/env python3
"""Record a read-only snapshot of a real build directory as a bbdash test
fixture (specs/tasks.md "Fixtures").

Copies only a small allow-list of files — cookerdaemon log tail, console
log tails, conf/*.conf, a pruned slice of the latest buildstats run — never
tmp/work, never full buildstats history, never anything outside those. Never
writes to the source build directory. If any live bitbake process currently
resolves to the build dir, also captures its procfs facts to proc.json so
the fixture can exercise process-based state derivation on replay.

Usage:
    uv run python scripts/record-fixture.py BUILD_DIR FIXTURE_NAME
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from bbdash.collector import artifacts, procscan  # noqa: E402

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "..", "tests", "fixtures")
MAX_COMPLETED_TASKS = 10
SECRET_RE = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key)\s*[:=]")


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def write_json(path: str, data) -> None:
    write_text(path, json.dumps(data, indent=2, default=str))


def check_for_secrets(label: str, text: str) -> None:
    if SECRET_RE.search(text):
        print(f"warning: {label} matched a secret-like pattern; skipping it", file=sys.stderr)
        raise ValueError("possible secret")


def record_cookerdaemon(build_dir: str, dest: str) -> None:
    src = os.path.join(build_dir, "bitbake-cookerdaemon.log")
    text = artifacts.read_tail(src, artifacts.DEFAULT_TAIL_BYTES)
    if text is not None:
        write_text(os.path.join(dest, "bitbake-cookerdaemon.log"), text)


def record_lock(build_dir: str, dest: str) -> None:
    if os.path.isfile(os.path.join(build_dir, "bitbake.lock")):
        write_text(os.path.join(dest, "bitbake.lock"), "")


def record_conf(build_dir: str, dest: str) -> None:
    # bblayers.conf's existence (not content) is what discovery needs; write
    # a stub rather than copying real layer paths.
    if os.path.isfile(os.path.join(build_dir, "conf", "bblayers.conf")):
        write_text(os.path.join(dest, "conf", "bblayers.conf"), 'BBLAYERS = " "\n')

    for fname in ("local.conf", "site.conf", "auto.conf"):
        src = os.path.join(build_dir, "conf", fname)
        text = artifacts.read_tail(src, artifacts.CONF_TAIL_BYTES)
        if text is None:
            continue
        try:
            check_for_secrets(f"conf/{fname}", text)
        except ValueError:
            continue
        write_text(os.path.join(dest, "conf", fname), text)


def record_console_logs(build_dir: str, dest: str) -> None:
    for machine_dir, path in artifacts.find_console_logs(build_dir):
        text = artifacts.read_tail(path, artifacts.DEFAULT_TAIL_BYTES)
        if text is None:
            continue
        target = os.path.join(dest, "tmp", "log", "cooker", machine_dir, "console-latest.log")
        write_text(target, text)


def record_buildstats(build_dir: str, dest: str) -> None:
    latest = artifacts.find_latest_buildstats_dir(build_dir)
    if latest is None:
        return
    ts_name = os.path.basename(latest)
    tasks = artifacts.parse_buildstats_dir(latest)

    in_flight = [t for t in tasks if t.in_flight]
    completed = sorted((t for t in tasks if not t.in_flight), key=lambda t: t.ended_at or 0)
    selected = in_flight + completed[-MAX_COMPLETED_TASKS:]

    for task in selected:
        src = os.path.join(latest, task.build_id, task.task)
        text = artifacts.read_tail(src, artifacts.DEFAULT_TAIL_BYTES)
        if text is not None:
            write_text(os.path.join(dest, "tmp", "buildstats", ts_name, task.build_id, task.task),
                       text)

    proc_stat = os.path.join(latest, "reduced_proc_stat.log")
    text = artifacts.read_tail(proc_stat, artifacts.DEFAULT_TAIL_BYTES)
    if text is not None:
        write_text(os.path.join(dest, "tmp", "buildstats", ts_name, "reduced_proc_stat.log"), text)


def record_procs(build_dir: str, dest: str) -> None:
    result = procscan.scan()
    procs = result.by_build_dir().get(os.path.abspath(build_dir), [])
    if not procs:
        return
    data = [
        {"kind": p.kind, "build_dir_source": p.build_dir_source, "entry": asdict(p.entry),
         "descendants": [asdict(d) for d in p.descendants]}
        for p in procs
    ]
    write_json(os.path.join(dest, "proc.json"), data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir")
    parser.add_argument("fixture_name")
    args = parser.parse_args()

    build_dir = os.path.abspath(args.build_dir)
    if not os.path.isdir(build_dir):
        parser.error(f"not a directory: {build_dir}")

    dest = os.path.join(FIXTURES_ROOT, args.fixture_name)
    os.makedirs(dest, exist_ok=True)

    record_cookerdaemon(build_dir, dest)
    record_lock(build_dir, dest)
    record_conf(build_dir, dest)
    record_console_logs(build_dir, dest)
    record_buildstats(build_dir, dest)
    record_procs(build_dir, dest)

    print(f"recorded fixture at {dest}")


if __name__ == "__main__":
    main()
