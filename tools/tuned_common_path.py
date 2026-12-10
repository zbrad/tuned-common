"""Puts this repo's python/ directory on sys.path, so the tools can import tuned_common.

A tool runs as `python3 tools/<tool>.py`, so Python finds tools/ itself but not the
package beside it. Import this module before any tuned_common import:

    import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
    from tuned_common.release_label import ReleaseLabel

One place for the path, rather than a sys.path line in every tool.
"""

import sys
from pathlib import Path

PYTHON_DIR = str(Path(__file__).resolve().parent.parent / "python")

if PYTHON_DIR not in sys.path:
    sys.path.insert(0, PYTHON_DIR)
