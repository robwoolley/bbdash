# M6 spike: read-only event-stream client — findings

Status: research complete, feature **not recommended as scoped** · 2026-07-27

## Method

R8.2/M6 called for a spike into attaching a read-only UI event handler
(Toaster-style `setEventMask`) to a *live* cooker — a fundamentally
different kind of interaction than anything bbdash has done through M5:
every prior milestone reads files/`/proc` or, for M5, starts bitbake's
*own* short-lived cooker only after confirming nothing else is using the
build directory. Attaching to an *already-running* cooker as a second
client is a different risk category entirely, so before writing any code
or touching any build (scratch or otherwise), this spike read the actual
protocol implementation in the real bitbake checkout at
`~/Projects/oe-px4/bitbake-builds/oe-px4-sitl/layers/bitbake` — entirely
read-only, no bitbake process was started or connected to, no build
(scratch or real) was touched. The findings below turned out to be
strong and specific enough on their own to answer the key safety question
before any live experiment was needed; see "What wasn't done" at the end.

Files read: `lib/bb/event.py` (UI handler registry, event firing/queueing),
`lib/bb/server/process.py` (the modern `bitbake.sock` server — the
protocol actually in use, not the legacy XML-RPC server), `lib/bb/command.py`
(`setEventMask` RPC), `lib/bb/server/xmlrpcserver.py` (for comparison).

## Finding 1: the server accepts exactly one controller connection at a time

`BitBakeServer`'s main loop (`process.py`) holds a single
`self.controllersock` attribute, not a collection. When a new socket
connects while `self.controllersock` is already set, the code path is
explicit:

```python
if self.controllersock:
    serverlog("Queuing %s (%s)" % (str(ready), str(newconnections)))
    newconnections.append(controllersock)
else:
    serverlog("Accepting %s (%s)" % (str(ready), str(newconnections)))
    self.controllersock = controllersock
```

A second connection is **queued**, not concurrently served. It only gets
promoted to active controller — receiving `registerEventHandler`, the
event-filehandle handoff, everything — once the *first* controller
disconnects (`disconnect_client` pops the newest queued connection and
makes it the new `self.controllersock`).

**Consequence for R8.2's premise:** "attach a read-only observer alongside
a running build" isn't something the protocol supports. A `bbdash
--attach-events` client started while a real `bitbake` session is running
would sit queued, receiving nothing, until that session ends — at which
point bbdash's connection becomes the *only* session, observing whatever
comes after, not the build that was actually in progress when it attached.

## Finding 2: a queued connection can keep an idle cooker alive unexpectedly

Separately established (M1, `specs/design.md`'s environment facts): these
cooker daemons exit immediately once their client disconnects, because
`BB_SERVER_TIMEOUT` isn't set. The exact mechanism, read in
`disconnect_client`:

```python
if newconnections and not self.quit:
    conn = newconnections.pop(-1)
    ...
    self.controllersock = conn
elif not self.timeout and not ready:
    serverlog("No timeout, exiting.")
    self.quit = True
```

If bbdash's connection attempt is sitting in `newconnections` at the
moment the real session disconnects, this promotes it **instead of**
falling through to the exit check. A read-only observer that merely
*attempted* to attach — before ever receiving a single event — would keep
the cooker process alive past the point the user's own workflow expects
it to have exited, as an unexpected lingering background process tied to
their build directory.

## Finding 3: disconnecting a handler can silently break event delivery to a different, still-connected client

The RPC surface a network client actually calls
(`registerEventHandler`/`unregisterEventHandler` in both server
implementations) always passes `mainui=True` to
`bb.event.register_UIHhandler`/`unregister_UIHhandler` — there is no
parameter on the exposed RPC to request otherwise:

```python
# xmlrpcserver.py / process.py, both call sites:
self.event_handle = bb.event.register_UIHhandler(writer, True)
...
bb.event.unregister_UIHhandler(self.event_handle, True)
```

`register_UIHhandler(handler, mainui=True)` sets a **module-global**
`_uiready = <this handler's number>`. `unregister_UIHhandler(handlerNum,
mainui=True)` unconditionally sets `_uiready = False` — it does not check
whether `handlerNum` is actually the current `_uiready` value:

```python
def unregister_UIHhandler(handlerNum, mainui=False):
    if mainui:
        global _uiready
        _uiready = False
    ...
```

And `_uiready` isn't just a status flag — `fire_ui_handlers` uses it to
decide whether to deliver events at all:

```python
def fire_ui_handlers(event, d):
    if not _uiready:
        # No UI handlers registered yet, queue up the messages
        ui_queue.append(event)
        return
    ...
```

Given Finding 1 (only one controller, so in practice only one handler is
ever registered at a time on this modern server), this specific global-
stomping scenario mostly can't arise *simultaneously* with the current
process server — but it is a real landmine baked into the shared
`bb.event` module that any future or alternate server path (the legacy
XML-RPC server does allow concurrent handlers) inherits, and it means the
underlying primitive bbdash would be building on is not designed for
"a second, independent, disconnect-whenever-it-wants observer" as a
first-class concept — every real UI client assumes it *is* the session.

## Conclusion

**R8.2 as scoped — attach a read-only event observer alongside a live
build — is not recommended.** This isn't a tuning problem (a stricter
idle-check, a shorter attach window, etc. don't fix it): the protocol
itself has no concurrent-observer mode to attach into. The two ways to
use it safely both collapse into something bbdash already does or could
do more simply:

- Attach only when confirmed idle (like M5's `ensure_idle`) → but then
  there's no live build to observe, and you'd just become the sole
  session — no better than `bbdash inspect` already provides, at
  meaningfully higher risk (Finding 2's lingering-cooker effect applies
  even to an idle-gated attach, since "idle when checked" can change by
  the time the connection completes).
- Accept becoming *the* session (replacing/blocking the user's own UI) →
  directly violates CLAUDE.md's hard rule and the entire premise of a
  monitor that doesn't interfere.

This is, in effect, a validation of bbdash's architecture from M1 onward
by demonstrating the alternative doesn't work safely, rather than just
assuming passive observation was the only option. `Finding 2` in
particular is worth remembering if this is ever revisited: even a
same-idle-check-first `--attach-events` flag could leave a cooker running
longer than expected if the timing is unlucky.

## What wasn't done

No bitbake process was started, connected to, or otherwise touched —
scratch or real — during this spike; every finding above came from
reading the real, unmodified bitbake source. This was a deliberate choice
given how strong and specific the findings turned out to be (Finding 1
alone already answers whether the R8.2 premise is even architecturally
possible), not an oversight. If a live confirmatory experiment against a
genuinely disposable scratch build is still wanted — to observe Finding 2
actually happen, for instance — that hasn't been done and would need a
separate, throwaway bitbake environment (never the acceptance trees, per
the task) and real time/setup cost; happy to do it if you want empirical
confirmation on top of the source-level analysis above, but the
recommendation above doesn't depend on it.

## Task status

Per specs/tasks.md M6: "document interference findings before any feature
work" — this document is that; no `--attach-events` code was written, and
none is recommended as a next step given the findings.
