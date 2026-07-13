"""API-token resolution for the Voice Studio backend.

Backends launched with the VOICE_STUDIO_API_TOKEN env var require every
request (except /health) to carry the token via the `X-VS-Token` header.
Such a backend writes the token to `<DATA_DIR>/api_token` at startup so
local integrations can discover it. A backend launched without the env
var is fully open and ignores the header.

Resolution order (first hit wins):
  1. VS_API_TOKEN env var - explicit override, mirrors VS_BACKEND_PORT.
  2. A token our own launcher generated when it spawned the backend.
  3. Discovery: read `<dir>/api_token` from the candidate data dirs
     (VOICE_STUDIO_DATA_DIR, the platform default, the Mac App Store
     sandbox container), first existing file wins.
  4. None - send no header; the backend is assumed open.

The data-dir candidates mirror the desktop app's own resolution so the
two sides always agree on where the token file lives.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

TOKEN_FILE_NAME = "api_token"

# Legacy pre-sandbox data dir; still used when it holds an existing database
# (mirrors the desktop app's legacy data dir).
_LEGACY_DATA_DIR = Path.home() / "Documents" / "VoiceStudio"

# The Mac App Store build runs sandboxed, so its data dir lives inside the
# app's container rather than the regular Application Support path.
_MAS_CONTAINER_DATA_DIR = (
    Path.home()
    / "Library"
    / "Containers"
    / "com.voicestudio.private.appstore"
    / "Data"
    / "Library"
    / "Application Support"
    / "Voice Studio"
)

# Token handed to us by launcher.ensure_running() when it spawned the
# backend itself. Takes precedence over file discovery - no I/O needed.
_launcher_token: str | None = None


def set_launcher_token(token: str) -> None:
    """Record the token the launcher injected into a backend it spawned."""
    global _launcher_token
    _launcher_token = token


def _platform_app_data_dir() -> Path:
    """Mirror of the desktop app's platform data-dir resolution."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Voice Studio"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home()
        return base / "Voice Studio"
    # Linux and other Unix: follow the XDG data-dir convention.
    return Path.home() / ".local" / "share" / "VoiceStudio"


def _default_data_dir() -> Path:
    """Mirror of the desktop app's non-env resolution: keep using the
    legacy ~/Documents dir if it already holds a database, else the
    platform app-data dir."""
    if (_LEGACY_DATA_DIR / "voice_studio.db").exists():
        return _LEGACY_DATA_DIR
    return _platform_app_data_dir()


def candidate_token_paths() -> list[Path]:
    """Every place a backend might have written its api_token file, in
    priority order. Paths are returned whether or not they exist."""
    dirs: list[Path] = []
    env_dir = os.environ.get("VOICE_STUDIO_DATA_DIR")
    if env_dir:
        dirs.append(Path(env_dir).expanduser())
    dirs.append(_default_data_dir())
    if sys.platform == "darwin":
        dirs.append(_MAS_CONTAINER_DATA_DIR)

    paths: list[Path] = []
    seen: set[Path] = set()
    for d in dirs:
        p = d / TOKEN_FILE_NAME
        if p not in seen:
            seen.add(p)
            paths.append(p)
    return paths


def discover_token() -> str | None:
    """Read the first existing api_token file among the candidates.

    Returns None when no backend has written a token (open backend, or no
    backend at all)."""
    for path in candidate_token_paths():
        try:
            if path.is_file():
                token = path.read_text(encoding="utf-8").strip()
                if token:
                    return token
        except OSError:
            continue
    return None


def resolve_token() -> str | None:
    """Full resolution: env override → launcher-generated → file discovery."""
    env_token = os.environ.get("VS_API_TOKEN")
    if env_token and env_token.strip():
        return env_token.strip()
    if _launcher_token:
        return _launcher_token
    return discover_token()


def auth_failure_message() -> str:
    """Human-readable explanation for a persistent 401."""
    paths = ", ".join(str(p) for p in candidate_token_paths())
    return (
        "backend requires an API token; is Voice Studio running? "
        f"token discovery failed at {paths}. Set VS_API_TOKEN to the "
        "backend's token to override discovery."
    )
