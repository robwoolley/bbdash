# M3 acceptance run — remote SSH hosts

Status: passed with one honest gap · 2026-07-26

## What was verified

1. **Bundle standalone execution** (the load-bearing property of R6.2):
   `bbdash.collector.bundle.build_bundle()` was executed as a genuinely
   standalone script — fresh `python3 -I` subprocess, fed via stdin (the
   exact `ssh host python3 - ARGS < bundle` mechanism), no bbdash install
   or PYTHONPATH — and its JSON output compared byte-for-byte against
   calling `collect()` directly in-process. Matched exactly, including L1's
   level-gated `sources` map. (`tests/test_bundle.py`)

2. **SSH transport logic**: `bbdash.remote.collect_remote`/`collect_hosts`
   fully unit-tested via an injectable runner — success path, non-zero
   exit, timeout, unparseable output, and a missing `ssh` binary all
   produce the correct `HostResult` without raising. A partial-failure fan-
   out (one good host, one bad) confirmed the bad host's error never
   blocks the good host's result (R6.3). (`tests/test_remote.py`)

3. **CLI/MCP wiring**: `bbdash --all-hosts list` and the MCP `list_builds`
   tool's `hosts` parameter both merge local + remote snapshots correctly
   and report per-host failures without failing the whole call — verified
   with mocked `collect_hosts` (CLI/MCP tests) and, additionally, by hand
   against a real (deliberately unreachable) host:

   ```console
   $ bbdash --root .../finished-sample-yocto-sitl --all-hosts list
   warning: host 'buildbox': ssh exited 255: ssh: connect to host 127.0.0.1
   port 22: Connection refused
    HOST   ┃ BUILD DIR   ┃ STATE    ┃ TARGETS        ┃  PROGRESS ┃ WORKERS
   ━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━
    buildhost │ .../finish… │ finished │ mc:machine-a:… │ 2717/2717 │       -
   exit: 0
   ```

   Confirms: warning printed, local result still shown, HOST column
   appears once any build carries host attribution, exit code reflects the
   local (successful) portion.

## Known gap: no real SSH round-trip

This environment has no reachable SSH server (`ssh -o BatchMode=yes
localhost` refuses to connect — verified, not assumed) and no second
machine was available to test against. The transport code and the bundle
it ships have each been verified rigorously on their own, but the two have
never been exercised together against a genuine remote `sshd` — real
`ssh` connection setup (host key checking, agent forwarding, config file
resolution, actual network I/O) is exactly the part local mocking can't
cover.

**Before relying on this in production**, run once by hand against a real
host:

```console
$ bbdash --host <configured-name> list
```

and confirm the remote build list appears correctly. This is a config/
connectivity smoke test, not a code concern — nothing in the design implies
the real thing would behave differently from what's tested here, but it
hasn't been observed.

## Outcome

M3 (remote SSH hosts) is accepted on the strength of the bundle and
transport-logic verification above, with the real-`ssh` round-trip flagged
as an explicit follow-up rather than silently assumed.
