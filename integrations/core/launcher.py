"""Auto-launch the Voice Studio desktop app if its local backend is not responding.

The backend binds to 127.0.0.1:BACKEND_PORT (default 58391, overridable via
the VS_BACKEND_PORT env var). When the integration starts and finds the port
unresponsive, we spawn the .app bundle (macOS) or the binary (other) and
poll /health until it answers, with a hard timeout.
"""

from __future__ import annotations

import os
import platform
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from . import auth

BACKEND_PORT = int(os.environ.get("VS_BACKEND_PORT", "58391"))
BACKEND_HOST = os.environ.get("VS_BACKEND_HOST", "127.0.0.1")

# How long to wait for the app to start before giving up.
LAUNCH_TIMEOUT_SEC = float(os.environ.get("VS_LAUNCH_TIMEOUT", "45"))

# How often to poll while waiting.
LAUNCH_POLL_INTERVAL_SEC = 0.5


def base_url() -> str:
    return f"http://{BACKEND_HOST}:{BACKEND_PORT}"


def is_running(timeout: float = 0.5) -> bool:
    """Return True if the backend responds to /health within timeout."""
    try:
        r = httpx.get(f"{base_url()}/health", timeout=timeout)
        return r.status_code == 200
    except (httpx.ConnectError, httpx.TimeoutException, httpx.RequestError):
        return False


def _candidate_app_paths() -> list[Path]:
    """Best-effort list of where Voice Studio.app might live on this machine."""
    system = platform.system()
    paths: list[Path] = []

    explicit = os.environ.get("VS_APP_PATH")
    if explicit:
        paths.append(Path(explicit).expanduser())

    if system == "Darwin":
        paths.extend(
            [
                Path("/Applications/Voice Studio.app"),
                Path.home() / "Applications/Voice Studio.app",
            ]
        )
    elif system == "Windows":
        program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        paths.extend(
            [
                program_files / "Voice Studio" / "Voice Studio.exe",
            ]
        )

    return [p for p in paths if p.exists()]


def _spawn(app: Path, extra_env: dict[str, str] | None = None) -> None:
    """Launch the app detached so it survives this process exiting.

    `extra_env` vars are injected into the child's environment (used to
    hand the backend its VOICE_STUDIO_API_TOKEN).
    """
    system = platform.system()
    extra_env = extra_env or {}
    if system == "Darwin":
        # `open -a` is detached by default and does the right thing
        # whether the app is running or not. `--env` forwards env vars
        # through LaunchServices (a plain shell env wouldn't survive).
        cmd = ["open"]
        for key, value in extra_env.items():
            cmd.extend(["--env", f"{key}={value}"])
        cmd.append(str(app))
        result = subprocess.run(cmd, check=False, capture_output=True)
        if result.returncode != 0 and extra_env:
            # Very old macOS without `open --env`: launch without the token.
            # The backend then runs open (no auth), which still works - the
            # client's header is simply ignored.
            subprocess.run(["open", str(app)], check=False)
    elif system == "Windows":
        # CREATE_NEW_PROCESS_GROUP + DETACHED_PROCESS keeps it alive.
        DETACHED = 0x00000008
        subprocess.Popen(
            [str(app)],
            creationflags=DETACHED,
            close_fds=True,
            env={**os.environ, **extra_env},
        )
    else:
        # Linux: best effort.
        subprocess.Popen(
            [str(app)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
            env={**os.environ, **extra_env},
        )


class LaunchError(RuntimeError):
    """Raised when the desktop app can't be found or fails to start."""


def ensure_running(timeout: float = LAUNCH_TIMEOUT_SEC) -> None:
    """Block until the backend responds to /health, launching the app if needed.

    Raises LaunchError if no app bundle is locatable, or the backend never
    becomes ready within `timeout` seconds.
    """
    if is_running():
        return

    candidates = _candidate_app_paths()
    if not candidates:
        raise LaunchError(
            "Voice Studio backend isn't responding on "
            f"{base_url()} and no Voice Studio app bundle was found in any of "
            "the standard locations. Open Voice Studio manually, or set "
            "VS_APP_PATH to the .app bundle (macOS) or .exe (Windows)."
        )

    app = candidates[0]
    print(f"[voicestudio] launching {app}", file=sys.stderr)
    # Protect the backend we're about to spawn with a fresh per-launch
    # token. The backend enforces it on every endpoint except /health, and
    # auth.resolve_token() hands it straight to the client - no file
    # discovery round-trip needed for self-spawned backends.
    token = secrets.token_hex(32)
    _spawn(app, extra_env={"VOICE_STUDIO_API_TOKEN": token})
    auth.set_launcher_token(token)

    # Poll until ready or timeout.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_running(timeout=0.4):
            return
        time.sleep(LAUNCH_POLL_INTERVAL_SEC)

    raise LaunchError(
        f"Voice Studio.app started but its backend never answered on "
        f"{base_url()} within {timeout}s. Check the app's Console logs."
    )
