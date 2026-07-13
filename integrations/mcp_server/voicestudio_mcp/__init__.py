"""Voice Studio MCP server - entry point package.

Exposes `main()`, the stdio entry the `voicestudio-mcp` console script
and `python -m voicestudio_mcp` both call.

Editable-install shim
---------------------
The shared `core` module lives at `integrations/core/` (sibling to this
package). Wheel installs vendor it via Hatch `force-include` so `import
core` works in any installed environment. For editable installs
(`pip install -e .` from this directory), we add the parent
`integrations/` directory to sys.path before any core import is attempted.
The shim is a no-op when the wheel-installed top-level `core` is already
importable.
"""

from __future__ import annotations

import sys
from pathlib import Path

# --- editable-install shim (safe no-op for installed wheels) -----------------
try:  # noqa: SIM105
    import core  # type: ignore  # noqa: F401
except ImportError:
    _here = Path(__file__).resolve().parent
    _integrations_dir = _here.parent.parent  # integrations/
    if (_integrations_dir / "core").is_dir():
        sys.path.insert(0, str(_integrations_dir))
# -----------------------------------------------------------------------------


def main() -> None:
    """Run the Voice Studio MCP stdio server.

    Imported lazily so the sys.path shim above runs first.
    """
    from .server import run

    run()


__all__ = ["main"]
