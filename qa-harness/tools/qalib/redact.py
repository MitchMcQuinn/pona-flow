"""Secret masking for everything the tools write to disk or print.

There is one implementation, ``sanitize()`` in ``qa-harness/track.py``; this module only
makes it importable from the tools. Use it for any text or file name a scenario or tool
writes itself. ``ctx.write_artifact()``, ``ui.shot()`` and the ledger already do.
"""

from __future__ import annotations

import sys

from . import config

if str(config.HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(config.HARNESS_DIR))

import track  # noqa: E402  (qa-harness/track.py)

sanitize = track.sanitize
find_secrets = track.find_secrets
mask_output = track.mask_output
scrub_tree = track.scrub_tree
