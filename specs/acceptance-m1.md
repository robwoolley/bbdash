# M1 acceptance run

Status: passed · 2026-07-26 · run against the two live build trees named in
`specs/requirements.md` "Acceptance environment", read-only, no live bitbake
process running at the time (both builds had stopped/finished).

## Environment at time of run

- `~/Projects/sample-yocto/bitbake-builds/sample-yocto-sitl/build` — finished earlier in
  this session (2717/2717 tasks, `mc:machine-a:sample-firmware-renode`, all
  succeeded); 20 buildstats runs accumulated across the session.
- `~/Projects/sample-yocto/bitbake-builds/meta-sample-machine-qemuarm/build`
  — never progressed past dependency resolution (`Nothing PROVIDES
  'baremetal-helloworld'`); `tmp/` was never created.
- No live `bitbake-server`/`bitbake-worker` process at run time.

## Checks

| Command | Against | Result |
|---|---|---|
| `bbdash --root <bitbake-builds> list` | both builds via one root | Both discovered; states `finished` and `unknown` correct; `†` shared-resource marker shown on both (common `.sstate-cache`/`.bitbake-setup-downloads`) |
| `bbdash status <sample-yocto-sitl/build>` | finished build | State `finished`, evidence `Tasks Summary: 2717 attempted, 0 failed`, target `mc:machine-a:sample-firmware-renode`, progress `2717/2717`, 10 recent tasks all `ok`, `SSTATE_DIR`/`DL_DIR` populated, `MACHINE`/`DISTRO` correctly `n/a` (never set in these conf files — verified independently, not a scraper miss) |
| `bbdash status <…qemuarm/build>` | unknown-state build | State `unknown`, evidence `no console log found`, target `baremetal-helloworld` (recovered from the daemon log despite no console log ever being written), `data gaps: buildstats: absent, console_log: absent` — correctly explicit rather than silently blank |
| `bbdash history <sample-yocto-sitl/build>` | finished build | 20 runs listed most-recent-first, task counts and durations plausible (2–1422 tasks, 0.4s–815s) |
| `bbdash history <…qemuarm/build>` | no-tmp build | `no buildstats history found`, exit code 2 |
| `bbdash --json list` | both | Valid JSON; L1 `sources` correctly omits the `buildstats` key entirely (never consulted at L1) rather than reporting it `absent` |

## Outcome

All checks matched the expected/derived state with no crashes, no writes to
either build directory, and no interaction with `bitbake.sock` or any bitbake
process. M1 (passive local CLI) is accepted.

## Known gaps carried forward (not blockers)

- A live "running" build was not available at acceptance time to re-confirm
  end-to-end (it was validated separately, mid-development, against a build
  that was running then — see the collector commit history); re-run this
  acceptance pass against a running build opportunistically before M2.
- `bbdash watch`'s live-refresh could not be visually confirmed in this
  sandboxed, non-TTY tool environment (rich suppresses intermediate frames
  without a real terminal) — needs an interactive check.
- `bbdash history` does not yet correlate a run's outcome against its
  historical console log (design.md open questions).
