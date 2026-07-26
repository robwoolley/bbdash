"""Passive build-state collector.

Hard rules (specs/requirements.md R1, specs/design.md):
- Read-only observation via /proc and build-directory files; never touch
  bitbake.sock or write inside a build directory.
- This package must stay stdlib-only: it is exported as a single file and
  piped over SSH to remote hosts in milestone 3.
"""
