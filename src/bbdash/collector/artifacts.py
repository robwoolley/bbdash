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
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

DEFAULT_TAIL_BYTES = 256 * 1024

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
