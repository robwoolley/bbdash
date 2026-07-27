"""Rich renderers for the CLI. Kept separate from cli.py so the collector
core and its data stay decoupled from any particular presentation.

``build_status_renderable`` returns a single composed Group rather than
printing directly, so both ``status`` (one-shot ``console.print``) and
``watch`` (repeated ``rich.live.Live.update``) share the exact same view."""

from __future__ import annotations

from rich.console import Console, Group
from rich.table import Table
from rich.text import Text

from bbdash.collector.model import Build, BuildState, Snapshot, SourceStatus

_STATE_STYLE = {
    BuildState.RUNNING: "bold green",
    BuildState.PARSING: "green",
    BuildState.IDLE_SERVER: "cyan",
    BuildState.FINISHED: "bold blue",
    BuildState.FAILED: "bold red",
    BuildState.STALE_LOCK: "yellow",
    BuildState.UNKNOWN: "dim",
}


def _state_text(state: BuildState) -> Text:
    return Text(state.value, style=_STATE_STYLE.get(state, ""))


def _progress_text(build: Build) -> str:
    if build.progress is None:
        return "-"
    return f"{build.progress.current}/{build.progress.total}"


def _shared_build_dirs(snapshot: Snapshot) -> set[str]:
    dirs: set[str] = set()
    for s in snapshot.shared:
        dirs.update(s.builds)
    return dirs


def render_list(snapshot: Snapshot, console: Console) -> None:
    table = Table(show_edge=False)
    show_host = any(b.host is not None for b in snapshot.builds)
    if show_host:
        table.add_column("HOST")
    table.add_column("BUILD DIR")
    table.add_column("STATE")
    table.add_column("TARGETS")
    table.add_column("PROGRESS", justify="right")
    table.add_column("WORKERS", justify="right")

    shared = _shared_build_dirs(snapshot)
    for build in snapshot.builds:
        marker = " †" if build.build_dir in shared else ""
        row = Text.assemble(build.build_dir, marker)
        cells = [row]
        if show_host:
            cells = [build.host or "-", row]
        table.add_row(
            *cells,
            _state_text(build.state),
            ", ".join(build.targets) or "-",
            _progress_text(build),
            str(len(build.workers)) if build.workers else "-",
        )
    console.print(table)
    if shared:
        console.print("† shares an sstate cache or downloads dir with another build")


def _config_table(build: Build) -> Table:
    table = Table(show_header=False, show_edge=False, box=None)
    table.add_column()
    table.add_column()
    c = build.config
    for label, value in (
        ("MACHINE", c.machine), ("DISTRO", c.distro),
        ("BB_NUMBER_THREADS", c.bb_number_threads), ("PARALLEL_MAKE", c.parallel_make),
        ("TMPDIR", c.tmpdir), ("SSTATE_DIR", c.sstate_dir), ("DL_DIR", c.dl_dir),
    ):
        value_text = Text(value) if value is not None else Text("n/a", style="dim")
        table.add_row(label, value_text)
    return table


def _workers_table(build: Build) -> Table:
    table = Table(show_edge=False)
    table.add_column("PID")
    table.add_column("CPU%", justify="right")
    table.add_column("TASK")
    for w in build.workers:
        task_text = ", ".join(f"{t.recipe}:{t.task}" for t in w.tasks) if w.tasks else "-"
        table.add_row(str(w.pid), f"{w.cpu_pct:.1f}" if w.cpu_pct is not None else "-", task_text)
    return table


def _recent_tasks_table(build: Build) -> Table:
    table = Table(show_edge=False)
    table.add_column("RECIPE")
    table.add_column("TASK")
    table.add_column("OUTCOME")
    table.add_column("DURATION", justify="right")
    for t in build.recent_tasks:
        duration = f"{t.duration_s:.2f}s" if t.duration_s is not None else "-"
        table.add_row(t.recipe, t.task, t.outcome, duration)
    return table


def build_status_renderable(build: Build) -> Group:
    parts: list = [
        Text.assemble((f"{build.root}  ", "bold"), build.build_dir),
        Text.assemble("state: ", _state_text(build.state)),
    ]
    for ev in build.state_evidence:
        parts.append(Text(f"  - {ev}", style="dim"))

    parts.append(Text(f"\ntargets: {', '.join(build.targets) or '-'}"))
    parts.append(Text(f"progress: {_progress_text(build)}"))

    parts.append(Text("\nconfig:"))
    parts.append(_config_table(build))

    if build.workers:
        parts.append(Text("\nworkers:"))
        parts.append(_workers_table(build))

    if build.recent_tasks:
        parts.append(Text("\nrecent tasks:"))
        parts.append(_recent_tasks_table(build))

    if build.errors:
        parts.append(Text("\nerrors:", style="bold red"))
        for err in build.errors:
            parts.append(Text(f"  {err}", style="red"))

    gaps = [(name, status) for name, status in sorted(build.sources.items())
            if status != SourceStatus.OK]
    if gaps:
        parts.append(Text("\ndata gaps:"))
        for name, status in gaps:
            parts.append(Text(f"  {name}: {status.value}", style="dim"))

    return Group(*parts)


def render_status(build: Build, console: Console) -> None:
    console.print(build_status_renderable(build))


def render_history(runs: list, console: Console) -> None:
    table = Table(show_edge=False)
    table.add_column("TIMESTAMP")
    table.add_column("TASKS", justify="right")
    table.add_column("DURATION", justify="right")
    for run in runs:
        duration = f"{run.duration_s:.1f}s" if run.duration_s is not None else "-"
        marker = " (latest)" if run.is_latest else ""
        table.add_row(run.timestamp + marker, str(run.task_count), duration)
    console.print(table)


def render_recipe_info(info, console: Console) -> None:
    table = Table(show_header=False, show_edge=False, box=None)
    table.add_column()
    table.add_column()
    for label, value in (
        ("Recipe", info.recipe), ("File", info.file), ("PN", info.pn),
        ("PV", info.pv), ("PR", info.pr), ("Summary", info.summary),
        ("License", info.license),
    ):
        table.add_row(label, Text(value) if value is not None else Text("n/a", style="dim"))
    console.print(table)
    console.print(f"\nDEPENDS ({len(info.depends)}): " + (", ".join(info.depends) or "-"))
    console.print(f"RDEPENDS ({len(info.rdepends)}): " + (", ".join(info.rdepends) or "-"))
