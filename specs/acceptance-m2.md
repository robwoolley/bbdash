# M2 acceptance run — MCP server

Status: passed · 2026-07-26

## Registration

Registered with Claude Code at **local** scope (user-specific, not committed
to the repo via a project `.mcp.json`):

```console
$ claude mcp add bbdash -- uv run --extra mcp bbdash mcp
Added stdio MCP server bbdash with command: uv run --extra mcp bbdash mcp to local config

$ claude mcp list
Checking MCP server health...
bbdash: uv run --extra mcp bbdash mcp - ✓ Connected
```

## Verification method

Registering an MCP server mid-session doesn't make its tools callable in
the *same* Claude Code session — like the project's own custom slash
commands, that needs a session restart to pick up. Rather than wait for a
restart, this was verified by driving the server's real stdio JSON-RPC
transport directly with the `mcp` SDK's own client (`ClientSession` +
`stdio_client`), spawning the exact command registered above
(`uv run --extra mcp bbdash mcp`). This is a stricter check than the unit
tests in `tests/test_mcp_server.py`, which call the underlying Python
functions directly and never exercise the transport layer.

All calls below are read-only, against the recorded fixtures in
`tests/fixtures/` (never a real build directory).

## Transcript

```
=== list_tools ===
- list_builds: readOnlyHint=True
- build_status: readOnlyHint=True
- list_tasks: readOnlyHint=True
- build_history: readOnlyHint=True
- tail_log: readOnlyHint=True

=== list_builds(roots=[fixtures]) ===
  .../finished-sample-yocto-sitl: finished
  .../stale-lock-bitbake-src-checkout: stale-lock
  .../unknown-no-tmp-dir: unknown

=== build_status('.../finished-sample-yocto-sitl') ===
  state=finished targets=['mc:machine-a:sample-firmware-renode']
  progress={'current': 2717, 'total': 2717}

=== list_tasks('.../finished-sample-yocto-sitl') ===
  workers=0 recent_tasks=10
  first recent task: {'recipe': 'sample-firmware-renode', 'task': 'do_deploy',
                       'outcome': 'ok', 'mc': None, 'duration_s': 2.3}

=== build_history('.../finished-sample-yocto-sitl') ===
  runs=[{'timestamp': '20260726153551', 'task_count': 10,
         'duration_s': 5.77, 'is_latest': True}]

=== tail_log('.../finished-sample-yocto-sitl', log='console', n=3) ===
  path=.../finished-sample-yocto-sitl/tmp/log/cooker/qemux86-64/console-latest.log
  | NOTE: Running noexec task 2716 of 2717 (...do_rm_work_all)
  | NOTE: Running noexec task 2717 of 2717 (...do_build)
  | NOTE: Tasks Summary: Attempted 2717 tasks of which 2520 didn't need
    to be rerun and all succeeded.

=== build_status('.../unknown-no-tmp-dir') — degraded/unknown scenario ===
  state=unknown
  sources={'procfs': 'ok', 'cookerdaemon_log': 'ok', 'console_log': 'absent',
           'conf': 'ok', 'buildstats': 'absent'}

=== build_status('/tmp/definitely-not-a-build-dir') — error path ===
  {"error": "no build directory found at or above '/tmp/definitely-not-a-build-dir'"}
```

## Outcome

All 5 tools (`list_builds`, `build_status`, `list_tasks`, `build_history`,
`tail_log`) round-tripped correctly over the real stdio transport: normal
results, a degraded/`unknown`-state build with an honest `sources` map, and
a not-found error path. Every tool reports `readOnlyHint=True`,
`destructiveHint=False`. This closes out milestone 2 (MCP server) per
`specs/tasks.md`.

## Follow-up (not a blocker)

- Re-verify with an actual Claude Code session that picked up the
  registration fresh (post-restart), asking it to call `list_builds`/
  `build_status` in conversation, as a final sanity check that the tool
  descriptions read well to a live LLM rather than just a scripted client.
