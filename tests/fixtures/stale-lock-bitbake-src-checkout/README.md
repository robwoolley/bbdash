Recorded from `~/Projects/bitbake-src-checkout` (2026-07-26): this is bitbake's
own source checkout, not a configured build directory — it has no real
`conf/bblayers.conf` of its own (stubbed here so discovery can find it as a
fixture). A stale `bitbake.lock` and a garbage cookerdaemon.log (repeated
`can't open file .../bitbake-server` errors from a broken venv) were left
behind from some earlier, unrelated invocation. Good coverage for: lock
present with no owning process, and a cookerdaemon log that doesn't match
the expected line format at all.
