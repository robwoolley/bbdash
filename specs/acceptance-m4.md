# M4 acceptance run — web dashboard

Status: passed, one real bug found and fixed · 2026-07-26

## What was verified

1. **API correctness** (`tests/test_web.py`, FastAPI `TestClient`, in-process):
   `/api/snapshot` against the real recorded fixtures — explicit root,
   multiple roots, default level (L2, confirmed by `buildstats: ok` and a
   populated `recent_tasks`), forced L1 (confirmed `buildstats` key absent
   from `sources`), no-builds-found still returns `200` with an empty list
   (not an error — a dashboard should show "no builds", not fail to load),
   and an unknown host name surfaces in `host_errors`.

2. **Real end-to-end smoke test**: started the actual `bbdash serve`
   process (`uvicorn`, real socket, real port), hit it with `curl` —
   `/api/snapshot` and `/` both returned correctly — then shut it down
   cleanly (confirmed via `ps` afterward that no server process remained).

3. **Real browser rendering**: loaded the live page in headless Chrome and
   captured a screenshot (not just static-HTML inspection — this
   confirmed the client-side JavaScript actually executes and populates
   the table, since a JS exception during `render()` would have left it
   empty). Confirmed: table renders with correct build dirs, state
   color-coding, targets, progress, and the `†` shared-resource marker.

## Bug found via the real-browser check (not caught by unit tests)

The first screenshot showed **4** builds where only 3 were expected — a
live, currently-running build on this machine
(`~/Projects/sample-yocto/bitbake-builds/sample-yocto-sitl/build`) appeared even though
the command was `bbdash --root tests/fixtures --no-procfs serve`. Root
cause: `cli.py`'s `serve` command never threaded the CLI's `--no-procfs`
flag through to the web app at all — `/api/snapshot`'s own `no_procfs`
query parameter defaulted to `False` independently, so procfs-based
discovery (R2.1: a live bitbake process's build dir is included regardless
of `--root`) silently pulled in that unrelated live build.

Fixed by giving the FastAPI app state a `default_no_procfs` flag that
`run()` sets from the CLI's flag, with the query parameter (now `bool |
None`) able to override it per-request. Re-screenshotted after the fix:
exactly the 3 requested fixtures appear. Added
`tests/test_app_state_default_no_procfs_used_when_query_param_omitted` and
a query-overrides-default counterpart so this can't silently regress.

This is exactly the kind of gap that only surfaces when you actually run
the thing end-to-end against real state, rather than only against
TestClient calls that always pass `no_procfs` explicitly — worth noting for
future milestones too.

## Known gap: click-to-expand interaction not browser-automation-tested

The screenshot confirms the table *renders* correctly, which requires the
page's JavaScript to have executed without a fatal error. It does not
confirm that clicking a row actually expands the detail panel (config,
workers, recent tasks, errors) — that would need a headless-browser
automation script (e.g. Puppeteer) driving an actual click, which wasn't
set up for this pass. The rendering logic was reviewed by hand and the
same data is exercised via `bbdash status`'s equivalent CLI rendering
(already verified in specs/acceptance-m1.md), but the drill-down
interaction specifically hasn't been clicked in anger. Worth a quick manual
check in a real browser before considering this fully done.

## Outcome

M4 (web dashboard) is accepted: API and rendering verified two independent
ways (unit tests + real browser screenshot), one real integration bug
found and fixed as a direct result of the stronger verification, with the
one remaining interaction gap named rather than assumed.
