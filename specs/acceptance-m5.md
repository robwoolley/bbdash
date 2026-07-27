# M5 acceptance run — tinfoil inspect

Status: passed for everything verifiable without executing real tinfoil ·
2026-07-27 · one real gap, see below.

## What was verified

1. **Idle-check guard** (`ensure_idle`, prior commit): confirmed against the
   real acceptance-environment build trees (read-only) and via fixture/
   synthetic-process tests. Unconditional — `inspect_recipe` cannot be
   called without passing through it first.

2. **Tinfoil API surface**: read (never executed) `lib/bb/tinfoil.py` and
   `lib/bb/main.py` in the real bitbake checkout at
   `~/Projects/oe-px4/bitbake-builds/oe-px4-sitl/layers/bitbake` to confirm,
   from source, three load-bearing facts before writing any code against
   them: `Tinfoil` supports the `with` context-manager protocol;
   `parse_recipe(pn)` is the correct high-level call; and bblayers.conf
   resolution happens relative to the process's cwd (confirmed via the
   docstring in `main.py`: "assumed there is a conf/bblayers.conf available
   in cwd or in BBPATH"), which is why `inspect_recipe` runs the subprocess
   with `cwd=build_dir`.

3. **`find_bitbake_dir` discovery**: the primary heuristic (bitbake-setup's
   `<root>/layers/bitbake`) was checked directly against the real build
   tree (`find_bitbake_dir` correctly returned
   `.../oe-px4-sitl/layers/bitbake`). The ancestor-walk fallback (for
   poky-style `poky/bitbake` alongside `poky/meta`, a layout not present on
   this machine) was verified against a synthetic directory structure built
   for that purpose, plus unit tests for both conventions and the
   not-found case.

4. **Subprocess plumbing** (`inspect_recipe`): the generated tinfoil script
   was confirmed to `compile()` correctly (catches template/brace-escaping
   mistakes before they'd ever reach a real subprocess). All of
   `inspect_recipe`'s control flow — success, tinfoil-reported error,
   non-zero exit with no JSON, unparseable output, timeout, missing
   interpreter — is covered via an injectable runner (fake stand-ins, no
   real bitbake needed), the same pattern `bbdash.remote`'s `SSHRunner`
   uses.

5. **CLI wiring**: real end-to-end run against a live fixture confirmed the
   `BitbakeNotFoundError` path (no bitbake near the fixture, as expected)
   and the no-build-found exit code 2; the success/`--json`/not-idle paths
   were verified with `inspect_recipe` mocked at the CLI layer.

## The one real gap: tinfoil was never actually executed

Everything above avoids running real tinfoil against a real bitbake
checkout — deliberately. Doing so writes into the build directory (parse
cache updates, a `bitbake.lock` for the duration of the call) even when
idle, which is a real side effect on an actual project, not something to
trigger casually while building the feature. So: the literal
`import bb.tinfoil; ... tinfoil.parse_recipe(recipe)` call path — the part
that can't be faked — has not been exercised even once.

**Before relying on this**, run it once by hand against a real, currently-
idle build:

```console
$ bbdash inspect ~/path/to/a/build --recipe some-real-recipe
```

and confirm the output looks right (recipe file path, PV/PR, DEPENDS all
plausible) and that nothing unexpected happened to the build directory
afterward (a fresh/updated parse cache under `cache/` is expected and
harmless; anything else would be worth investigating). This wasn't run as
part of this pass — ask first if you'd like it done now, since it does
touch a real project directory.

## Outcome

M5 is accepted for the parts that could be verified without side effects;
the real-tinfoil-execution gap above is flagged explicitly rather than
assumed away, matching how M3's no-reachable-SSH-host gap was handled.
