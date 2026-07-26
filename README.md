# BitBake Dashboard (`bbdash`)

Passive monitor for concurrent BitBake builds: reports which builds are
running across independent project directories — their state, targets,
workers, and tasks — using only `/proc` and read-only build-directory
artifacts. It never connects to `bitbake.sock` and never interferes with a
build.

Status: milestone 1 (local CLI) in progress. See [specs/](specs/) for the
requirements, design, and task plan.

## Usage

```console
$ uv run bbdash version
$ uv run bbdash list       # (planned) one line per discovered build
$ uv run bbdash status DIR # (planned) detailed view of one build
```

## Development

```console
$ uv sync
$ uv run pytest
$ uv run ruff check
```

Spec-driven: `specs/tasks.md` is the work queue; `CLAUDE.md` documents the
hard rules (non-interference with live builds, stdlib-only collector,
fixture-only tests).
