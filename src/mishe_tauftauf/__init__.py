"""Plantable mishe-tauftauf runtime core."""

import os as _os

# A process must read one release even when the moving pin changes under it.
# Units name ``runtime/current/src`` in PYTHONPATH, so each later import opens
# whichever release the symlink names at that moment while modules already in
# sys.modules came from the old one.  On 2026-12-25 05:16Z the debounce-health
# unit slept through a pin move and its lazy import of plant_boot loaded the new
# producers.py against the old core.dispatch_record, failing on a symbol the old
# module lacked.  Resolving this package's directory once keeps every submodule
# on the release that started the process.
__path__ = [_os.path.realpath(_os.path.dirname(_os.path.abspath(__file__)))]

__version__ = "0.1.0"
