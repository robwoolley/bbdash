"""`bbdash inspect`: recipe metadata via tinfoil (R8.1, M5).

bbdash's core promise is passive observation (CLAUDE.md's hard rule: never
connect to bitbake.sock, never run bitbake/tinfoil against a live build).
`bbdash inspect` is the one deliberate exception -- it invokes the build's
own bitbake/tinfoil to query recipe metadata, which is read-only against
that metadata but NOT read-only against the *cooker*: tinfoil either
attaches to a running server or starts its own, and either way it takes
bitbake.lock (and, parsing recipes, writes/updates the build's parse
cache). Calling it against a build with any live process or any lock file
risks contending with, or blocking, a real build -- `ensure_idle` is the
gate every entry point here passes through first, reusing the same
passive collector every other bbdash interface uses.

Verified against a real bitbake checkout (read-only inspection of
lib/bb/tinfoil.py and lib/bb/main.py, never executed against a live
build): `Tinfoil` is a context manager (`with bb.tinfoil.Tinfoil() as
tinfoil: tinfoil.prepare(...)`); it resolves conf/bblayers.conf relative
to the process's *current working directory*, so the subprocess must run
with cwd=build_dir; and tinfoil.py computes its own bitbake bin/ path
relative to its own file location, so the only wiring bbdash needs to do
is put "<bitbake_dir>/lib" on sys.path before `import bb.tinfoil`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field

from bbdash.collector import collect

TINFOIL_TIMEOUT_S = 120.0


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


# --- locating "the build's own bitbake" -------------------------------------
#
# No single convention covers every Yocto project layout: bitbake-setup
# trees vendor it at <root>/layers/bitbake (verified against the real
# environment here); poky-derived checkouts nest it as a sibling of meta
# (poky/bitbake, poky/meta); others vendor it elsewhere entirely. This is a
# bounded, best-effort search over the layouts actually observed or commonly
# documented, not an exhaustive one -- `--bitbake-dir` is the escape hatch
# for anything it doesn't find.

_MAX_ANCESTOR_WALK = 6
_BBLAYERS_ASSIGNMENT_RE = re.compile(r'^BBLAYERS\s*[:?]?\??=\s*"(?P<value>.*)"$')


def _looks_like_bitbake_dir(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "lib", "bb", "tinfoil.py"))


def _layers_from_bblayers_conf(build_dir: str) -> list[str]:
    """Best-effort BBLAYERS extraction: a plain quoted-string assignment
    with ${TOPDIR} substitution and backslash-continued lines (the common,
    bitbake-generated shape), not full bitbake variable expansion."""
    path = os.path.join(build_dir, "conf", "bblayers.conf")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []

    joined_lines = []
    buffer = ""
    for raw_line in text.splitlines():
        buffer = f"{buffer} {raw_line.strip()}" if buffer else raw_line.strip()
        if buffer.endswith("\\"):
            buffer = buffer[:-1].rstrip()
            continue
        joined_lines.append(buffer)
        buffer = ""
    if buffer:
        joined_lines.append(buffer)

    layers: list[str] = []
    for line in joined_lines:
        m = _BBLAYERS_ASSIGNMENT_RE.match(line.strip())
        if m:
            value = m.group("value").replace("${TOPDIR}", build_dir)
            layers.extend(v for v in value.split() if v)
    return layers


def _ancestor_bitbake_candidates(seed: str) -> list[str]:
    candidates = []
    path = os.path.abspath(seed)
    seen = set()
    for _ in range(_MAX_ANCESTOR_WALK):
        parent = os.path.dirname(path)
        if parent == path or parent in seen:
            break
        seen.add(parent)
        candidates.append(os.path.join(parent, "bitbake"))
        path = parent
    return candidates


def find_bitbake_dir(build_dir: str) -> str | None:
    """Locate the bitbake checkout this build directory should use.

    Tries, in order: the bitbake-setup convention
    (<build_dir>/../layers/bitbake); a "bitbake" sibling at each bounded
    ancestor level of build_dir itself and of every layer path declared in
    conf/bblayers.conf (covers poky-style poky/bitbake + poky/meta, and
    re-covers the bitbake-setup case too). Returns None if nothing matched.
    """
    build_dir = os.path.abspath(build_dir)

    candidates = [os.path.join(os.path.dirname(build_dir), "layers", "bitbake")]
    seeds = [build_dir, *_layers_from_bblayers_conf(build_dir)]
    for seed in seeds:
        candidates.extend(_ancestor_bitbake_candidates(seed))

    for candidate in candidates:
        candidate = os.path.normpath(candidate)
        if _looks_like_bitbake_dir(candidate):
            return candidate
    return None


# --- tinfoil invocation ------------------------------------------------------

InspectRunner = Callable[[list[str], str, float], "subprocess.CompletedProcess[str]"]


class BitbakeNotFoundError(Exception):
    """Raised when no bitbake checkout could be located or the given one is invalid."""


class TinfoilError(Exception):
    """Raised when the tinfoil subprocess fails or returns something unparseable."""


@dataclass
class RecipeInfo:
    recipe: str
    file: str | None = None
    pn: str | None = None
    pv: str | None = None
    pr: str | None = None
    summary: str | None = None
    license: str | None = None
    depends: list[str] = field(default_factory=list)
    rdepends: list[str] = field(default_factory=list)


# recipe/lib_dir are embedded via repr() (safe against quoting/injection
# regardless of content) rather than passed as argv, keeping the runner's
# signature to plain (argv, cwd, timeout) like the rest of bbdash's
# subprocess-invocation code (bbdash.remote's SSHRunner).
_TINFOIL_SCRIPT_TEMPLATE = """
import json
import sys

sys.path.insert(0, {lib_dir!r})
import bb.tinfoil

recipe = {recipe!r}
try:
    with bb.tinfoil.Tinfoil() as tinfoil:
        tinfoil.prepare(config_only=False)
        d = tinfoil.parse_recipe(recipe)
        pn = d.getVar("PN") or recipe
        info = {{
            "recipe": recipe,
            "file": d.getVar("FILE"),
            "pn": pn,
            "pv": d.getVar("PV"),
            "pr": d.getVar("PR"),
            "summary": d.getVar("SUMMARY"),
            "license": d.getVar("LICENSE"),
            "depends": (d.getVar("DEPENDS") or "").split(),
            "rdepends": (d.getVar("RDEPENDS:" + pn) or "").split(),
        }}
except Exception as e:
    print(json.dumps({{"error": f"{{type(e).__name__}}: {{e}}"}}))
    sys.exit(1)
else:
    print(json.dumps(info))
"""


def default_inspect_runner(
    argv: list[str], cwd: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
    )


def inspect_recipe(
    build_dir: str,
    recipe: str,
    *,
    bitbake_dir: str | None = None,
    timeout: float = TINFOIL_TIMEOUT_S,
    runner: InspectRunner = default_inspect_runner,
    proc_root: str = "/proc",
) -> RecipeInfo:
    """Query one recipe's metadata via the build's own bitbake/tinfoil.

    Always checks ensure_idle() first -- this can't be bypassed by a
    caller forgetting to call it separately. Runs tinfoil in a subprocess
    with cwd=build_dir (bitbake resolves conf/bblayers.conf relative to
    cwd) using bbdash's own Python interpreter with the bitbake checkout's
    lib/ directory added to sys.path.

    Raises BuildNotIdleError, BitbakeNotFoundError, or TinfoilError --
    never returns partial/guessed data on failure.
    """
    ensure_idle(build_dir, proc_root=proc_root)
    build_dir = os.path.abspath(build_dir)

    bb_dir = bitbake_dir or find_bitbake_dir(build_dir)
    if bb_dir is None:
        raise BitbakeNotFoundError(
            f"could not locate a bitbake checkout for {build_dir} (tried the "
            "bitbake-setup convention and layers referenced in conf/bblayers.conf); "
            "pass an explicit bitbake_dir"
        )
    if not _looks_like_bitbake_dir(bb_dir):
        raise BitbakeNotFoundError(f"{bb_dir} does not look like a bitbake checkout")

    lib_dir = os.path.join(bb_dir, "lib")
    script = _TINFOIL_SCRIPT_TEMPLATE.format(lib_dir=lib_dir, recipe=recipe)
    argv = [sys.executable, "-c", script]

    try:
        proc = runner(argv, build_dir, timeout)
    except subprocess.TimeoutExpired as e:
        raise TinfoilError(f"tinfoil timed out after {timeout}s") from e
    except OSError as e:
        raise TinfoilError(f"could not run tinfoil subprocess: {e}") from e

    if proc.returncode != 0 and not (proc.stdout or "").strip():
        raise TinfoilError(
            f"tinfoil subprocess exited {proc.returncode}: {(proc.stderr or '').strip()[:1000]}"
        )

    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise TinfoilError(f"could not parse tinfoil output: {e}") from e

    if "error" in doc:
        raise TinfoilError(f"tinfoil could not parse recipe {recipe!r}: {doc['error']}")

    return RecipeInfo(**doc)
