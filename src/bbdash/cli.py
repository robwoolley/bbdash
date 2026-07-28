"""bbdash command-line interface."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

import typer
from rich.console import Console
from rich.live import Live

import bbdash
from bbdash.collector import collect, find_enclosing_build_dir
from bbdash.collector.model import Snapshot
from bbdash.config import load_config
from bbdash.history import list_history
from bbdash.inspect import (
    TINFOIL_TIMEOUT_S,
    BitbakeNotFoundError,
    BuildNotIdleError,
    TinfoilError,
    inspect_recipe,
)
from bbdash.remote import collect_merged
from bbdash.render import (
    build_status_renderable,
    render_history,
    render_list,
    render_recipe_info,
    render_status,
)

err_console = Console(stderr=True)

app = typer.Typer(
    name="bbdash",
    help="BitBake Dashboard — passive monitor for concurrent BitBake builds.",
    no_args_is_help=True,
)
console = Console()

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NO_BUILDS = 2

MIN_WATCH_INTERVAL_S = 1.0


@dataclass
class GlobalOpts:
    json_output: bool = False
    roots: list[str] = field(default_factory=list)
    no_procfs: bool = False
    hosts: list[str] = field(default_factory=list)
    all_hosts: bool = False


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"bbdash {bbdash.__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Emit the Snapshot JSON schema."),
    root: list[str] = typer.Option(
        [], "--root", help="Build root to scan (repeatable). Defaults to config file, then cwd."
    ),
    no_procfs: bool = typer.Option(
        False, "--no-procfs", help="Skip the /proc scan; artifact-only, deterministic."
    ),
    host: list[str] = typer.Option(
        [], "--host",
        help="Also query this configured remote host (repeatable; see config.toml [[hosts]]).",
    ),
    all_hosts: bool = typer.Option(
        False, "--all-hosts", help="Also query every configured remote host."
    ),
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True,
        help="Print the bbdash version and exit.",
    ),
) -> None:
    ctx.obj = GlobalOpts(json_output=json_output, roots=root, no_procfs=no_procfs,
                          hosts=host, all_hosts=all_hosts)


@app.command()
def version() -> None:
    """Print the bbdash version."""
    typer.echo(f"bbdash {bbdash.__version__}")


def _resolve_roots(opts: GlobalOpts) -> list[str]:
    if opts.roots:
        return opts.roots
    cfg = load_config()
    if cfg.roots:
        return cfg.roots
    return [os.getcwd()]


def _collect_merged(roots: list[str], level: int, opts: GlobalOpts) -> Snapshot:
    """Local collect() plus, if --host/--all-hosts was given, every matching
    configured remote host, merged into one Snapshot (shared with MCP/web
    via bbdash.remote.collect_merged). A host that fails or isn't found is
    printed as a warning on stderr and simply omitted from the result
    (R6.3) — it never fails the command."""
    snap, host_errors = collect_merged(
        roots, level, no_procfs=opts.no_procfs, host_names=opts.hosts, all_hosts=opts.all_hosts
    )
    for name, err in host_errors.items():
        err_console.print(f"[yellow]warning: host {name!r}: {err}[/yellow]")
    return snap


def _emit(snap: Snapshot, opts: GlobalOpts, render) -> None:
    if opts.json_output:
        typer.echo(snap.to_json(indent=2))
    else:
        render(snap)
    if not snap.builds:
        raise typer.Exit(EXIT_NO_BUILDS)


@app.command("list")
def list_builds(ctx: typer.Context) -> None:
    """One line per discovered build (state, targets, progress).

    With --host/--all-hosts, also queries those configured remote hosts
    over SSH (agentless — no bbdash install needed there) and merges their
    builds in; a host that fails to respond is reported as a warning and
    simply left out, never failing the whole command.
    """
    opts: GlobalOpts = ctx.obj
    snap = _collect_merged(_resolve_roots(opts), level=1, opts=opts)
    _emit(snap, opts, lambda s: render_list(s, console))


@app.command()
def status(
    ctx: typer.Context,
    dir: str | None = typer.Argument(None, help="Build dir (default: enclosing build of cwd)."),
    detail: bool = typer.Option(False, "--detail", help="Force L2 detail (already the default)."),
    fast: bool = typer.Option(False, "--fast", help="Force L1 overview (skip worker/task detail)."),
) -> None:
    """Detailed report for one build."""
    opts: GlobalOpts = ctx.obj
    start = dir or os.getcwd()
    target = find_enclosing_build_dir(start)
    level = 1 if fast and not detail else 2

    if target is not None:
        snap = collect([target], level=level, no_procfs=opts.no_procfs)
    else:
        snap = collect(_resolve_roots(opts) if dir is None else [dir], level=level,
                        no_procfs=opts.no_procfs)
        if len(snap.builds) > 1:
            console.print(
                f"[yellow]{len(snap.builds)} builds found; specify one:[/yellow]"
            )
            render_list(snap, console)
            raise typer.Exit(EXIT_ERROR)

    if opts.json_output:
        typer.echo(snap.to_json(indent=2))
    elif snap.builds:
        render_status(snap.builds[0], console)
    if not snap.builds:
        raise typer.Exit(EXIT_NO_BUILDS)


@app.command()
def watch(
    ctx: typer.Context,
    dir: str | None = typer.Argument(None, help="Build dir (default: enclosing build of cwd)."),
    interval: float = typer.Option(2.0, "--interval", help="Refresh interval in seconds."),
) -> None:
    """Live-refreshing view of one build (passive polling only)."""
    opts: GlobalOpts = ctx.obj
    interval = max(interval, MIN_WATCH_INTERVAL_S)
    start = dir or os.getcwd()
    target = find_enclosing_build_dir(start)
    roots = [target] if target is not None else (_resolve_roots(opts) if dir is None else [dir])

    try:
        with Live(console=console, refresh_per_second=1) as live:
            while True:
                snap = collect(roots, level=2, no_procfs=opts.no_procfs)
                if snap.builds:
                    live.update(build_status_renderable(snap.builds[0]))
                else:
                    live.update("no builds found")
                time.sleep(interval)
    except KeyboardInterrupt:
        raise typer.Exit(EXIT_OK) from None


@app.command()
def history(
    ctx: typer.Context,
    dir: str | None = typer.Argument(None, help="Build dir (default: enclosing build of cwd)."),
) -> None:
    """Past buildstats runs for one build, most recent first (L3).

    Duration is derived from the run's own task timestamps (first Started to
    last Ended); per-run success/failure is not yet correlated against the
    matching historical console log (specs/design.md open question) and is
    left out rather than guessed at.
    """
    opts: GlobalOpts = ctx.obj
    start = dir or os.getcwd()
    target = find_enclosing_build_dir(start)
    if target is None:
        console.print(f"[red]no build dir found under {start}[/red]")
        raise typer.Exit(EXIT_NO_BUILDS)

    runs = list_history(target)

    if opts.json_output:
        typer.echo(json.dumps({"runs": [vars(r) for r in runs]}, indent=2))
    elif runs:
        render_history(runs, console)
    else:
        console.print("[dim]no buildstats history found[/dim]")
    if not runs:
        raise typer.Exit(EXIT_NO_BUILDS)


@app.command()
def mcp() -> None:
    """Run the MCP stdio server for LLM clients (requires the 'mcp' extra)."""
    try:
        from bbdash.mcp_server import run as run_mcp_server
    except ImportError as e:
        console.print(
            "[red]MCP support isn't installed.[/red] Run "
            "`uv sync --extra mcp` (from a checkout) or "
            "`pip install bbdash\\[mcp]`."
        )
        raise typer.Exit(EXIT_ERROR) from e
    run_mcp_server()


@app.command()
def serve(
    ctx: typer.Context,
    dir: str | None = typer.Argument(None, help="Build or root dir to serve (default: cwd)."),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Address to bind (localhost by default)."),
    port: int = typer.Option(8765, "--port", help="Port to listen on."),
) -> None:
    """Run the local web dashboard (requires the 'web' extra)."""
    opts: GlobalOpts = ctx.obj
    start = dir or os.getcwd()
    target = find_enclosing_build_dir(start)
    roots = [target] if target is not None else (_resolve_roots(opts) if dir is None else [dir])
    try:
        from bbdash.web import run as run_web_server
    except ImportError as e:
        console.print(
            "[red]Web dashboard support isn't installed.[/red] Run "
            "`uv sync --extra web` (from a checkout) or "
            "`pip install bbdash\\[web]`."
        )
        raise typer.Exit(EXIT_ERROR) from e
    console.print(f"Serving on http://{bind}:{port} — Ctrl-C to stop")
    try:
        run_web_server(roots, host=bind, port=port, no_procfs=opts.no_procfs)
    except KeyboardInterrupt:
        raise typer.Exit(EXIT_OK) from None


@app.command()
def inspect(
    ctx: typer.Context,
    dir: str | None = typer.Argument(None, help="Build dir (default: enclosing build of cwd)."),
    recipe: str = typer.Option(..., "--recipe", help="Recipe (PN) to query, e.g. 'busybox'."),
    bitbake_dir: str | None = typer.Option(
        None, "--bitbake-dir",
        help="Explicit bitbake checkout to use, if auto-detection picks the wrong one.",
    ),
    timeout: float = typer.Option(
        TINFOIL_TIMEOUT_S, "--timeout", help="Seconds to allow tinfoil before giving up."
    ),
) -> None:
    """Recipe metadata (info, DEPENDS/RDEPENDS) via the build's own bitbake/tinfoil.

    The one command in bbdash that isn't purely passive: it refuses outright
    (BuildNotIdleError) if the build shows any sign of being active -- a live
    process or even just a bitbake.lock file -- since tinfoil takes that same
    lock and updates the build's parse cache. Never used by any other bbdash
    command or the polling loop; only runs when you explicitly ask for it.
    """
    opts: GlobalOpts = ctx.obj
    start = dir or os.getcwd()
    target = find_enclosing_build_dir(start)
    if target is None:
        console.print(f"[red]no build dir found under {start}[/red]")
        raise typer.Exit(EXIT_NO_BUILDS)

    try:
        info = inspect_recipe(target, recipe, bitbake_dir=bitbake_dir, timeout=timeout)
    except (BuildNotIdleError, BitbakeNotFoundError, TinfoilError) as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_ERROR) from e

    if opts.json_output:
        typer.echo(json.dumps(vars(info), indent=2))
    else:
        render_recipe_info(info, console)


def main() -> None:
    app()
