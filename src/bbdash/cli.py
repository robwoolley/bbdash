"""bbdash command-line interface."""

import typer

import bbdash

app = typer.Typer(
    name="bbdash",
    help="BitBake Dashboard — passive monitor for concurrent BitBake builds.",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"bbdash {bbdash.__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True,
        help="Print the bbdash version and exit.",
    ),
) -> None:
    pass


@app.command()
def version() -> None:
    """Print the bbdash version."""
    typer.echo(f"bbdash {bbdash.__version__}")


def main() -> None:
    app()
