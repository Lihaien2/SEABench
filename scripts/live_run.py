#!/usr/bin/env python3
"""Windows wrapper for team_run_pair.py: patches the official diff-path bug.

Usage::

    python scripts/live_run.py run --adapter official --allow-live-api ...

The patch is identical in effect to the Linux path semantics: before writing
a workspace diff, create its parent directory. No decision, gate, or safety
logic is touched, and no official file is modified.
"""

from __future__ import annotations

import pathlib
import sys

_original_write_text = pathlib.Path.write_text


def _write_text_with_parent(self, data, *args, **kwargs):
    if "workspace_diffs" in str(self):
        self.parent.mkdir(parents=True, exist_ok=True)
    return _original_write_text(self, data, *args, **kwargs)


pathlib.Path.write_text = _write_text_with_parent

_SCRIPTS = pathlib.Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import team_run_pair  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(team_run_pair.main())
