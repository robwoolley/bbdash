"""Idle-check guard for `bbdash inspect` (R8.1, M5).

bbdash's core promise is passive observation (CLAUDE.md's hard rule: never
connect to bitbake.sock, never run bitbake/tinfoil against a live build).
`bbdash inspect` is the one deliberate exception -- it invokes the build's
own bitbake/tinfoil to query recipe metadata, which is read-only against
that metadata but NOT read-only against the *cooker*: tinfoil either
attaches to a running server or starts its own, and either way it takes
bitbake.lock. Calling it against a build with any live process or any lock
file risks contending with, or blocking, a real build.

`ensure_idle` is the gate every inspect entry point must pass through
first. It reuses the same passive collector every other bbdash interface
uses -- no new process-scanning logic, no new way to be wrong about
whether a build is live.
"""

from __future__ import annotations

import os

from bbdash.collector import collect


class BuildNotIdleError(Exception):
    """Raised by ensure_idle when a build shows any evidence of being active."""


def ensure_idle(build_dir: str, *, proc_root: str = "/proc") -> None:
    """Raise BuildNotIdleError unless build_dir shows no evidence at all of
    an active build: no live bitbake-server/worker/client process resolves
    to it, AND no bitbake.lock file exists.

    Deliberately has no way to skip the process scan (no `no_procfs`
    passthrough like collect() itself takes): this function exists purely
    as a safety gate, and a boolean that could silently disable the
    live-process check is exactly the kind of footgun a safety gate can't
    have. `proc_root` exists only so tests can point it at a fake tree
    instead of skipping the scan.

    The lock check is deliberately independent of (and stricter than) the
    collector's own state derivation: a lock file with no matching live
    process there gets classified as state "stale-lock" for reporting
    purposes, but "any evidence of an active build" (R8.1) means this guard
    treats *any* lock file as disqualifying, on the assumption that our own
    confidence a lock is truly stale could be wrong -- and being wrong here
    means a tinfoil invocation contending with a real build.
    """
    build_dir = os.path.abspath(build_dir)

    snap = collect([build_dir], level=1, proc_root=proc_root)
    build = next((b for b in snap.builds if b.build_dir == build_dir), None)

    if build is not None and build.server is not None:
        raise BuildNotIdleError(
            f"{build_dir}: live bitbake-server process (pid {build.server.pid}) -- "
            "refusing to run tinfoil against an active build"
        )

    lock_path = os.path.join(build_dir, "bitbake.lock")
    if os.path.isfile(lock_path):
        raise BuildNotIdleError(
            f"{build_dir}: bitbake.lock is present -- refusing to run tinfoil. "
            "The lock may be stale, but this guard treats any lock as evidence "
            "of a possibly-active build rather than trusting that judgment."
        )
