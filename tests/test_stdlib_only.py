"""Guard: bbdash.collector must import with all third-party modules blocked.

The collector is exported as a single file and piped over SSH to remote hosts
(specs/requirements.md R6.2), so it may only ever import the standard library.
"""

import subprocess
import sys

BLOCKER = """
import sys

ALLOWED_TOP_LEVEL = set(sys.stdlib_module_names) | {"bbdash", "__main__"}

class ThirdPartyBlocker:
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in ALLOWED_TOP_LEVEL:
            raise ImportError(f"third-party import blocked in collector: {name}")
        return None

sys.meta_path.insert(0, ThirdPartyBlocker())

import bbdash.collector
import bbdash.collector.model
"""


def test_collector_is_stdlib_only() -> None:
    result = subprocess.run(
        [sys.executable, "-c", BLOCKER],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
