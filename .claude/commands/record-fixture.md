---
description: Record a read-only test fixture from a real build directory
---

Capture a test fixture from the build directory given in $ARGUMENTS (or ask
which of the known read-only trees in CLAUDE.md to use).

Rules: read-only access to the source tree — copy only small allow-listed
files (`bitbake-cookerdaemon.log` tail, `tmp/log/cooker/*/console-latest.log`
tail, `conf/*.conf`, a pruned `tmp/buildstats/<latest>/` subset, `bitbake.lock`
metadata). If bitbake processes are live, also capture their `/proc` facts
(pid, comm, cmdline, cwd, ppid, stat) into `proc.json`. Sanitize nothing
secret is copied (check conf files for tokens/URLs with credentials).

Write the fixture to `tests/fixtures/<scenario-name>/`, add a scenario test
asserting the expected derived state, and run the test suite.
