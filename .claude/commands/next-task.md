---
description: Implement the next unchecked task from specs/tasks.md
---

Open `specs/tasks.md` and find the first unchecked `[ ]` task in the current
milestone (topmost milestone with unchecked items). Re-read the relevant
sections of `specs/requirements.md` and `specs/design.md` for that task.

Then: implement it, add/extend tests (fixtures only — never real builds),
run `uv run pytest` and `uv run ruff check`, and check the task off in
`specs/tasks.md` in the same change. If the implementation needed to diverge
from the design, update `specs/design.md` too and say what changed and why.

Honor the hard rules in CLAUDE.md, especially non-interference with live
builds and the stdlib-only collector.

$ARGUMENTS
