"""Parsers for build-directory artifacts (cookerdaemon log, console log,
buildstats, conf files) — the co-equal data source alongside procfs
(specs/design.md: cooker daemons here exit seconds after a build ends, so
process scanning alone misses builds).

All reads are read-only, tolerate missing/rotated/truncated files (R1.5
degrade-don't-abort), and bound their cost by reading a tail window rather
than the whole file — `bitbake-cookerdaemon.log` accumulates across every
invocation for the life of a build directory and is never rotated, so it can
grow far larger than any one build's-worth of useful history.
"""

from __future__ import annotations

import ast
import glob
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

DEFAULT_TAIL_BYTES = 256 * 1024
MAX_RECENT_ERRORS = 10
CONF_TAIL_BYTES = 1024 * 1024  # conf files are small; this is a defensive cap

_LINE_RE = re.compile(r"^(?P<pid>\d+)\s+(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<msg>.*)$")
_RUNNING_COMMAND_RE = re.compile(r"^Running command (\[.*\])$")
_BUILD_COMMANDS = {"buildTargets", "buildFile"}


def read_tail(path: str, tail_bytes: int = DEFAULT_TAIL_BYTES) -> str | None:
    """Read the last ``tail_bytes`` of a file as text, or None if unreadable.

    Drops a possibly-truncated first line when the read doesn't start at the
    beginning of the file, matching ``tail -c`` semantics.
    """
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            truncated = size > tail_bytes
            if truncated:
                f.seek(size - tail_bytes)
            data = f.read()
    except OSError:
        return None

    text = data.decode("utf-8", "replace")
    if truncated:
        _, _, text = text.partition("\n")
    return text


def read_head(path: str, head_bytes: int = DEFAULT_TAIL_BYTES) -> str | None:
    """Read the first ``head_bytes`` of a file as text, or None if unreadable.

    Mirrors read_tail but from the start of the file — needed for content
    that only ever appears near the top (e.g. console-latest.log's "Build
    Configuration" banner, printed once at the start of parsing): a
    tail-window read would miss it entirely once the file grows past the
    tail size, which real console logs observed on this project do (up to
    ~500KB, well past the 256KB default tail window).
    """
    try:
        with open(path, "rb") as f:
            data = f.read(head_bytes)
            truncated = len(data) == head_bytes and f.read(1) != b""
    except OSError:
        return None

    text = data.decode("utf-8", "replace")
    if truncated:
        text, _, _ = text.rpartition("\n")
    return text


@dataclass
class DaemonCommand:
    """One ``Running command [...]`` invocation parsed from the daemon log."""

    pid: int
    command: str  # "buildTargets" | "buildFile"
    targets: list[str]
    task: str | None  # e.g. "build", "configure", "cleansstate" (buildTargets only)


@dataclass
class CookerDaemonInfo:
    """Facts extracted from ``bitbake-cookerdaemon.log`` (tail window only)."""

    path: str
    last_command: DaemonCommand | None = None
    parsing_state: str | None = None  # "started" | "completed" | None
    exited_after_last_command: bool = False
    last_activity_at: str | None = None  # ISO-8601, from file mtime
    evidence: list[str] = field(default_factory=list)


_EXIT_MARKERS = ("Exiting", "No timeout, exiting.")
_PARSE_MARKERS = {
    "Parsing started": "started",
    "Parsing completed": "completed",
    "Parse cache valid": "completed",
}


def parse_cookerdaemon_log(
    path: str, tail_bytes: int = DEFAULT_TAIL_BYTES
) -> CookerDaemonInfo | None:
    """Parse the tail of a cookerdaemon log; None if the file is absent/unreadable."""
    text = read_tail(path, tail_bytes)
    if text is None:
        return None

    info = CookerDaemonInfo(path=path)
    try:
        info.last_activity_at = datetime.fromtimestamp(
            os.path.getmtime(path), tz=timezone.utc
        ).isoformat(timespec="seconds")
    except OSError:
        pass

    saw_command_line = False
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if not m:
            continue
        msg = m.group("msg")

        cmd_m = _RUNNING_COMMAND_RE.match(msg)
        if cmd_m:
            try:
                parsed = ast.literal_eval(cmd_m.group(1))
            except (ValueError, SyntaxError):
                parsed = None
            if isinstance(parsed, list) and parsed and parsed[0] in _BUILD_COMMANDS:
                targets_arg = parsed[1] if len(parsed) > 1 else []
                targets = targets_arg if isinstance(targets_arg, list) else [targets_arg]
                task = parsed[2] if len(parsed) > 2 and isinstance(parsed[2], str) else None
                info.last_command = DaemonCommand(
                    pid=int(m.group("pid")), command=parsed[0], targets=targets, task=task
                )
                info.parsing_state = None
                info.exited_after_last_command = False
                saw_command_line = True
            continue

        if not saw_command_line:
            continue  # only track lifecycle events for the current session

        if msg in _PARSE_MARKERS:
            info.parsing_state = _PARSE_MARKERS[msg]
            info.exited_after_last_command = False
        elif any(msg.startswith(marker) for marker in _EXIT_MARKERS):
            info.exited_after_last_command = True

    if info.last_command is not None:
        info.evidence.append(
            f"last command: {info.last_command.command}"
            f"({info.last_command.targets}, task={info.last_command.task})"
            f" pid={info.last_command.pid}"
        )
    if info.parsing_state:
        info.evidence.append(f"parsing: {info.parsing_state}")
    if info.exited_after_last_command:
        info.evidence.append("cookerdaemon exited after last command")

    return info


_TASK_PROGRESS_RE = re.compile(
    r"^NOTE: Running (?:noexec )?task (?P<current>\d+) of (?P<total>\d+) \((?P<taskid>.*)\)$"
)
_TASKS_SUMMARY_RE = re.compile(
    r"^NOTE: Tasks Summary: Attempted (?P<attempted>\d+) tasks of which "
    r"(?P<not_rerun>\d+) didn't need to be rerun and "
    r"(?:(?P<failed>\d+) failed|all succeeded)\.$"
)
# Task ids look like "[mc:<config>:][virtual:<provider>:]<path>/<pn>[_<pv>].bb:<task>"
_TASK_ID_RE = re.compile(
    r"^(?:mc:(?P<mc>[^:]+):)?(?:virtual:(?P<virtual>[^:]+):)?"
    r"(?P<path>[^:]+):(?P<task>do_\w+)$"
)


@dataclass
class TasksSummary:
    attempted: int
    not_rerun: int
    failed: int


@dataclass
class TaskId:
    recipe: str
    task: str
    mc: str | None = None
    virtual: str | None = None


def parse_task_id(taskid: str) -> TaskId | None:
    """Parse a bitbake task identifier, e.g. from a "Running task" NOTE line.

    Recipe name is the .bb basename with any trailing ``_<version>`` suffix
    stripped (best-effort — bitbake doesn't expose PN/PV to log consumers).
    """
    m = _TASK_ID_RE.match(taskid)
    if not m:
        return None
    basename = os.path.basename(m.group("path"))
    if basename.endswith(".bb"):
        basename = basename[: -len(".bb")]
    pn, sep, pv = basename.rpartition("_")
    recipe = pn if sep and pv[:1].isdigit() else basename
    return TaskId(recipe=recipe, task=m.group("task"), mc=m.group("mc"), virtual=m.group("virtual"))


@dataclass
class ConsoleLogInfo:
    """Facts extracted from one ``tmp/log/cooker/<machine>/console-latest.log``."""

    machine_dir: str
    path: str
    progress: tuple[int, int] | None = None
    last_taskid: str | None = None
    recent_errors: list[str] = field(default_factory=list)
    tasks_summary: TasksSummary | None = None
    last_activity_at: str | None = None


def find_console_logs(build_dir: str) -> list[tuple[str, str]]:
    """Return (machine_dir, resolved_path) for every console-latest.log under
    ``tmp/log/cooker/*``. Tolerates a missing tmp/log/cooker tree entirely and
    dangling symlinks (log rotated away since discovery)."""
    pattern = os.path.join(build_dir, "tmp", "log", "cooker", "*", "console-latest.log")
    found = []
    for link in sorted(glob.glob(pattern)):
        resolved = os.path.realpath(link)
        if os.path.isfile(resolved):
            machine_dir = os.path.basename(os.path.dirname(link))
            found.append((machine_dir, resolved))
    return found


def parse_console_log(
    machine_dir: str, path: str, tail_bytes: int = DEFAULT_TAIL_BYTES
) -> ConsoleLogInfo | None:
    text = read_tail(path, tail_bytes)
    if text is None:
        return None

    info = ConsoleLogInfo(machine_dir=machine_dir, path=path)
    try:
        info.last_activity_at = datetime.fromtimestamp(
            os.path.getmtime(path), tz=timezone.utc
        ).isoformat(timespec="seconds")
    except OSError:
        pass

    for line in text.splitlines():
        m = _TASK_PROGRESS_RE.match(line)
        if m:
            info.progress = (int(m.group("current")), int(m.group("total")))
            info.last_taskid = m.group("taskid")
            continue

        m = _TASKS_SUMMARY_RE.match(line)
        if m:
            failed = int(m.group("failed")) if m.group("failed") else 0
            info.tasks_summary = TasksSummary(
                attempted=int(m.group("attempted")),
                not_rerun=int(m.group("not_rerun")),
                failed=failed,
            )
            continue

        if line.startswith("ERROR:"):
            info.recent_errors.append(line)
            if len(info.recent_errors) > MAX_RECENT_ERRORS:
                info.recent_errors.pop(0)

    return info


def parse_all_console_logs(
    build_dir: str, tail_bytes: int = DEFAULT_TAIL_BYTES
) -> list[ConsoleLogInfo]:
    """Parse every discovered console log; skips any that vanish mid-scan."""
    logs = []
    for machine_dir, path in find_console_logs(build_dir):
        info = parse_console_log(machine_dir, path, tail_bytes)
        if info is not None:
            logs.append(info)
    return logs


# --- "Build Configuration" banner --------------------------------------
#
# bitbake.conf's base.bbclass prints a "Build Configuration (mc:<name>):"
# banner once per multiconfig at the start of every console-latest.log, via
# BUILDCFG_VARS -- verified in the real openembedded-core checkout here:
# BUILDCFG_VARS = "BB_VERSION BUILD_SYS NATIVELSBSTRING TARGET_SYS MACHINE
# SDKMACHINE DISTRO DISTRO_VERSION TUNE_FEATURES" (layers can and do append
# to it, e.g. meta-ros adding ROS_DISTRO/ROS_VERSION -- this parser doesn't
# assume a fixed var list, it just captures whatever KEY = "value" lines
# appear in the banner section). Confirmed absent from BUILDCFG_VARS and
# never printed anywhere else in a real console log: BB_NUMBER_THREADS,
# PARALLEL_MAKE, TMPDIR -- those remain conf-file-scrape-only (R1.5: still
# null when genuinely not available passively, not guessed).

_BUILDCFG_HEADER_RE = re.compile(r'^Build Configuration(?: \(mc:(?P<mc>[^)]*)\))?:$')
_BUILDCFG_VAR_RE = re.compile(r'^(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s+= "(?P<value>[^"]*)"$')


def parse_build_configuration_banners(text: str) -> dict[str, dict[str, str]]:
    """Parse every "Build Configuration (mc:...):" banner in some console
    log text into {mc_name: {VAR: value}}; mc_name "" is the default/
    non-multiconfig banner. A later banner for the same mc (e.g. a re-parse
    within the same tail window) overwrites an earlier one -- last, and
    therefore most recent, wins. Lines within a banner that aren't KEY =
    "value" (e.g. a layer-revision line for a layer with no git info, just
    the layer name) are skipped, not treated as an error or a boundary."""
    banners: dict[str, dict[str, str]] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        header_m = _BUILDCFG_HEADER_RE.match(lines[i].strip())
        if not header_m:
            i += 1
            continue
        mc = header_m.group("mc") or ""
        current: dict[str, str] = {}
        i += 1
        while i < len(lines) and lines[i].strip() != "":
            var_m = _BUILDCFG_VAR_RE.match(lines[i].strip())
            if var_m:
                current[var_m.group("key")] = var_m.group("value")
            i += 1
        banners[mc] = current
    return banners


def read_build_configuration(
    path: str, head_bytes: int = DEFAULT_TAIL_BYTES
) -> dict[str, dict[str, str]]:
    """read_head + parse_build_configuration_banners for one console log
    file; {} if the file is unreadable or has no banner in the head
    window (e.g. a from-scratch parse that hasn't reached it yet)."""
    text = read_head(path, head_bytes)
    if text is None:
        return {}
    return parse_build_configuration_banners(text)


# --- buildstats -------------------------------------------------------------
#
# tmp/buildstats/<YYYYMMDDHHMMSS>/ (one dir per bitbake invocation, timestamp
# sorts chronologically) contains, per verified live-build layout:
#   build_stats                        overall "Build Started"/"Elapsed time"
#                                       blocks, one per multiconfig config
#   reduced_proc_stat.log               1 Hz host CPU fractions (see below)
#   reduced_proc_diskstats.log          host disk I/O (not parsed here)
#   reduced_proc_pressure/{cpu,io,memory}.log   PSI samples (not parsed here)
#   <pn>-<pv>-r<pr>/do_<task>            per-task stats, one file per task
#
# BitBake writes a task's stats file incrementally, not atomically: caught
# live moments after a task started, a file held only "Event: TaskStarted"
# and "Started: ..." — no "<build_id>: <task>" line yet, let alone Ended.
# (An earlier version of this comment claimed the opposite, based on only
# ever having seen finished files; a real in-flight compile proved that
# wrong.) Identity therefore comes from the path (directory=build_id,
# filename=task), never from content, so a task caught at any point in its
# write sequence — including the very first instant, an empty file — is
# still correctly reported as in-flight rather than silently dropped.
#
# Recipe identifiers differ in shape between sources by design, not by bug:
# console-log task ids use the recipe *filename* (BPN, e.g. "libffi" from
# libffi_3.5.2.bb), while buildstats directories use PN (e.g.
# "libffi-native-3.5.2-r0") — BitBake appends "-native" to PN for native
# variants without renaming the recipe file. `recipe` here is PN-derived and
# will carry that suffix; callers that need to correlate with console-log
# task ids should not assume byte-for-byte equality.

_RECIPE_DIR_RE = re.compile(r"^(?P<rest>.+)-r\d+$")
_ELAPSED_RE = re.compile(r"^Elapsed time:\s*([\d.]+)\s*seconds?$")


@dataclass
class TaskStats:
    build_id: str  # buildstats directory name, e.g. "sample-firmware-1.17.0-r0"
    recipe: str  # best-effort PN with version/revision stripped
    task: str
    started_at: float | None = None  # epoch seconds
    ended_at: float | None = None  # epoch seconds; None => in-flight
    status: str | None = None  # "PASSED" | "FAILED" | None (in-flight)
    elapsed_s: float | None = None

    @property
    def in_flight(self) -> bool:
        return self.ended_at is None


def find_latest_buildstats_dir(build_dir: str) -> str | None:
    root = os.path.join(build_dir, "tmp", "buildstats")
    try:
        entries = [e for e in os.listdir(root) if os.path.isdir(os.path.join(root, e))]
    except OSError:
        return None
    if not entries:
        return None
    return os.path.join(root, sorted(entries)[-1])


def _recipe_from_build_id(build_id: str) -> str:
    m = _RECIPE_DIR_RE.match(build_id)
    rest = m.group("rest") if m else build_id
    pn, sep, pv = rest.rpartition("-")
    return pn if sep and pv[:1].isdigit() else rest


def parse_task_stats_file(path: str) -> TaskStats | None:
    """Parse one buildstats task file. These are small (no rotation risk),
    so the tail read is a safety cap rather than a routine truncation.

    Identity (build_id, task) comes from the path — buildstats directory
    name and filename — not file content. Verified live that bitbake writes
    this file incrementally rather than atomically: a task caught right as
    it starts may contain only "Event: TaskStarted"/"Started: ..." with the
    "<build_id>: <task>" line not yet flushed. Deriving identity from
    content would silently drop exactly the in-flight tasks this file exists
    to expose.
    """
    task = os.path.basename(path)
    if not task.startswith("do_"):
        return None
    build_id = os.path.basename(os.path.dirname(path))

    text = read_tail(path, DEFAULT_TAIL_BYTES)
    if text is None:
        return None

    status = None
    started_at = ended_at = elapsed_s = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("Started:"):
            try:
                started_at = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Ended:"):
            try:
                ended_at = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Status:"):
            status = line.split(":", 1)[1].strip()
        elif line.startswith("Elapsed time:"):
            m = _ELAPSED_RE.match(line)
            if m:
                elapsed_s = float(m.group(1))

    return TaskStats(
        build_id=build_id,
        recipe=_recipe_from_build_id(build_id),
        task=task,
        started_at=started_at,
        ended_at=ended_at,
        status=status,
        elapsed_s=elapsed_s,
    )


def parse_buildstats_dir(buildstats_dir: str) -> list[TaskStats]:
    """Parse every per-task stats file under buildstats_dir/<recipe>/do_*."""
    tasks: list[TaskStats] = []
    try:
        names = sorted(os.listdir(buildstats_dir))
    except OSError:
        return tasks
    for name in names:
        recipe_path = os.path.join(buildstats_dir, name)
        if name == "reduced_proc_pressure" or not os.path.isdir(recipe_path):
            continue
        try:
            task_files = sorted(os.listdir(recipe_path))
        except OSError:
            continue
        for fname in task_files:
            if not fname.startswith("do_"):
                continue
            stats = parse_task_stats_file(os.path.join(recipe_path, fname))
            if stats is not None:
                tasks.append(stats)
    return tasks


@dataclass
class SystemSample:
    timestamp: float
    user: float
    system: float
    iowait: float


def parse_reduced_proc_stat(
    path: str, tail_bytes: int = DEFAULT_TAIL_BYTES
) -> list[SystemSample]:
    """Parse reduced_proc_stat.log: repeating (timestamp, "u s io", blank)
    triples. A tail-truncated read may start mid-triple; such a lone leading
    fragment fails to pair up and is skipped rather than mis-parsed."""
    text = read_tail(path, tail_bytes)
    if text is None:
        return []

    lines = text.splitlines()
    samples: list[SystemSample] = []
    i = 0
    while i < len(lines):
        ts_line = lines[i].strip()
        if not ts_line:
            i += 1
            continue
        try:
            ts = float(ts_line)
        except ValueError:
            i += 1
            continue
        if i + 1 >= len(lines):
            break
        parts = lines[i + 1].split()
        i += 2
        if len(parts) != 3:
            continue
        try:
            user, system, iowait = (float(p) for p in parts)
        except ValueError:
            continue
        samples.append(SystemSample(timestamp=ts, user=user, system=system, iowait=iowait))
    return samples


# --- conf files ---------------------------------------------------------
#
# Naive key = value scrape, deliberately not a bitbake parser: no .bbclass
# includes, no overrides (:pn-foo etc.), no anonymous python, no full
# variable graph — just enough to answer "what sstate/downloads dir, what
# machine" without tinfoil (R3.7/R3.9; never touch tinfoil in default modes).
# Verified sufficient for bitbake-setup trees, where conf/site.conf carries
# absolute SSTATE_DIR/DL_DIR and conf/local.conf carries build-specific
# overrides (BBMULTICONFIG, INHERIT += "rm_work", TCLIBC, ...).
#
# Precedence approximates real BitBake include order for these three files
# (site.conf, then local.conf, then auto.conf, each able to override the
# last): "=" / ":=" always set; "?=" / "??=" set only if still unset. Any
# other operator (+=, .=, _append, override syntax, ...) is intentionally
# left unhandled — such lines are skipped rather than guessed at.

_CONF_LINE_RE = re.compile(
    r'^(?P<var>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>\?\?=|\?=|:=|=)\s*"(?P<value>[^"]*)"\s*$'
)
_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_CONF_FILE_ORDER = ("site.conf", "local.conf", "auto.conf")
_CONF_VAR_TO_FIELD = {
    "MACHINE": "machine",
    "DISTRO": "distro",
    "BB_NUMBER_THREADS": "bb_number_threads",
    "PARALLEL_MAKE": "parallel_make",
    "TMPDIR": "tmpdir",
    "SSTATE_DIR": "sstate_dir",
    "DL_DIR": "dl_dir",
}


@dataclass
class ConfSummary:
    """Best-effort conf scrape; field names match model.BuildConfig."""

    machine: str | None = None
    distro: str | None = None
    bb_number_threads: str | None = None
    parallel_make: str | None = None
    tmpdir: str | None = None
    sstate_dir: str | None = None
    dl_dir: str | None = None


def _apply_conf_file(path: str, values: dict[str, str], tail_bytes: int) -> None:
    text = read_tail(path, tail_bytes)
    if text is None:
        return
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _CONF_LINE_RE.match(line)
        if not m:
            continue
        var, op, value = m.group("var"), m.group("op"), m.group("value")
        if op in ("=", ":="):
            values[var] = value
        else:  # "?=" or "??="
            values.setdefault(var, value)


def scrape_build_conf(build_dir: str, tail_bytes: int = CONF_TAIL_BYTES) -> ConfSummary:
    values: dict[str, str] = {}
    for fname in _CONF_FILE_ORDER:
        _apply_conf_file(os.path.join(build_dir, "conf", fname), values, tail_bytes)

    # One-pass ${VAR} expansion using only what we scraped ourselves; a
    # reference to a variable bbdash didn't track (e.g. ${TOPDIR}) is left
    # unexpanded rather than guessed at.
    expanded = {k: _VAR_REF_RE.sub(lambda m: values.get(m.group(1), m.group(0)), v)
                for k, v in values.items()}

    kwargs = {
        field: expanded[var] for var, field in _CONF_VAR_TO_FIELD.items() if var in expanded
    }
    return ConfSummary(**kwargs)
