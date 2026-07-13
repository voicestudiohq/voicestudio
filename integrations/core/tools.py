"""High-level tool functions used by both MCP server and CLI.

Every function here:
  1. Calls launcher.ensure_running() so the desktop app is up
  2. Switches the backend to the right Service (one-at-a-time)
  3. Forwards to the client and persists the WAV to disk
  4. Returns a typed result the wrappers can serialize

Keep this file framework-agnostic. No MCP-specific or CLI-specific code.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .client import VoiceStudioClient
from .launcher import ensure_running
from .service_manager import ServiceManager
from .types import GenerateResult, HistoryItem, Profile, Service, Voice

# Where to drop generated WAV files when the caller doesn't specify.
_DEFAULT_OUT_DIR = Path(
    os.environ.get(
        "VS_OUTPUT_DIR",
        str(Path.home() / "Documents" / "VoiceStudio" / "integrations-out"),
    )
)


# ---------- shared session ----------

_client: VoiceStudioClient | None = None
_manager: ServiceManager | None = None


def session() -> tuple[VoiceStudioClient, ServiceManager]:
    """Lazily create + cache a single client/manager pair per process.

    Both MCP and CLI processes are short-lived; one shared client is fine.
    """
    global _client, _manager
    if _client is None:
        ensure_running()
        _client = VoiceStudioClient()
        _manager = ServiceManager(_client)
    assert _manager is not None
    return _client, _manager


def shutdown() -> None:
    """Free models and close the HTTP client. Call before process exits."""
    global _client, _manager
    if _manager is not None:
        try:
            _manager.idle()
        except Exception:  # noqa: BLE001
            pass
    if _client is not None:
        _client.close()
    _client = None
    _manager = None


# ---------- helpers ----------

def _save_wav(audio_bytes: bytes, slug: str, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or _DEFAULT_OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"{ts}_{slug}.wav"
    path.write_bytes(audio_bytes)
    return path


def _slugify(text: str, max_len: int = 32) -> str:
    safe = "".join(c if c.isalnum() else "_" for c in text.lower())[:max_len]
    return safe.strip("_") or "voice_studio"


# ---------- voice & profile listing ----------

def list_voices() -> list[Voice]:
    """Return every voice the user can synthesize with - built-in + custom."""
    client, _ = session()
    data = client.list_voices()
    out: list[Voice] = []
    for v in data.get("voices", []):
        out.append(
            Voice(
                id=v.get("id") or v.get("name", ""),
                name=v.get("name", ""),
                language=v.get("language", ""),
                description=v.get("description", ""),
                is_custom=False,
            )
        )
    for p in data.get("profiles", []):
        out.append(
            Voice(
                id=f"profile:{p['id']}",
                name=p.get("name", ""),
                language=p.get("language", ""),
                description=p.get("description", ""),
                is_custom=True,
            )
        )
    return out


def list_profiles() -> list[Profile]:
    client, _ = session()
    items = client.list_profiles()
    return [
        Profile(
            id=int(p["id"]),
            name=p.get("name", ""),
            description=p.get("description", ""),
            language=p.get("language", "en"),
            ref_text=p.get("ref_text", ""),
            audio_duration=p.get("audio_duration"),
        )
        for p in items
    ]


# ---------- speech generation ----------

def generate_speech(
    text: str,
    voice: str = "narrator",
    language: str = "en-us",
    style: str | None = None,
    out_dir: Path | None = None,
) -> GenerateResult:
    """Generate speech from text using a built-in voice (Service.TTS).

    `style` is forwarded as the `instruct` field - e.g. "very happy",
    "speak in a slow whisper". Pass None to use the model's default delivery.
    """
    client, manager = session()
    with manager.using(Service.TTS):
        wav = client.synthesize(text=text, speaker=voice, language=language, instruct=style)
    path = _save_wav(wav, _slugify(text), out_dir)
    return GenerateResult(audio_path=str(path), audio_bytes=wav)


def generate_with_profile(
    text: str,
    profile_id: int,
    language: str = "en-us",
    style: str | None = None,
    out_dir: Path | None = None,
) -> GenerateResult:
    """Generate speech using a saved cloned voice (Service.CLONE)."""
    client, manager = session()
    with manager.using(Service.CLONE):
        wav = client.synthesize_profile(
            text=text, profile_id=profile_id, language=language, instruct=style
        )
    path = _save_wav(wav, f"profile_{profile_id}", out_dir)
    return GenerateResult(audio_path=str(path), audio_bytes=wav)


# ---------- voice cloning ----------

def clone_voice(
    audio_path: str | Path,
    name: str,
    description: str = "",
    language: str = "en",
) -> Profile:
    """Save a reference recording as a reusable voice profile.

    Auto-transcription happens on the backend during creation.
    Switches to Service.ASR for the transcription step.
    """
    client, manager = session()
    with manager.using(Service.ASR):
        result = client.create_profile(
            name=name,
            ref_audio_path=audio_path,
            description=description,
            language=language,
        )
    profile_id = int(result["id"])
    # Refresh to get the populated record (transcript + duration).
    for p in list_profiles():
        if p.id == profile_id:
            return p
    return Profile(
        id=profile_id,
        name=name,
        description=description,
        language=language,
        ref_text="",
        audio_duration=None,
    )


def transcribe(
    audio_path: str | Path,
    max_seconds: float | None = None,
) -> str:
    """Transcribe an audio file (Service.ASR)."""
    client, manager = session()
    with manager.using(Service.ASR):
        return client.transcribe(audio_path=audio_path, max_seconds=max_seconds)


# ---------- voice design ----------

def design_voice(
    text: str,
    voice_description: str,
    language: str = "en-us",
    out_dir: Path | None = None,
) -> GenerateResult:
    """Synthesize speech with a voice generated from a text description.

    `voice_description` is a free-form prompt like
    "A warm, professional female voice with a soft British accent".
    Service.DESIGN.
    """
    client, manager = session()
    with manager.using(Service.DESIGN):
        wav = client.voice_design(
            text=text, voice_description=voice_description, language=language
        )
    path = _save_wav(wav, f"design_{_slugify(voice_description, 16)}", out_dir)
    return GenerateResult(audio_path=str(path), audio_bytes=wav)


# ---------- library / history ----------

def list_history(limit: int = 20, offset: int = 0) -> list[HistoryItem]:
    client, _ = session()
    items = client.list_history(limit=limit, offset=offset)
    out: list[HistoryItem] = []
    for it in items:
        out.append(
            HistoryItem(
                id=int(it["id"]),
                text=it.get("text", ""),
                voice=it.get("speaker", "") or it.get("voice", ""),
                language=it.get("language", ""),
                file_path=it.get("file_path", ""),
                created_at=it.get("created_at", ""),
                duration_sec=it.get("duration"),
                kind=it.get("kind", "speech"),
            )
        )
    return out


def download_from_history(record_id: int, out_dir: Path | None = None) -> Path:
    """Re-download a past generation. Doesn't touch any service."""
    client, _ = session()
    wav = client.download_history(record_id)
    return _save_wav(wav, f"history_{record_id}", out_dir)


def delete_from_history(record_id: int) -> None:
    client, _ = session()
    client.delete_history(record_id)


# ---------- system / status ----------

def health() -> dict:
    client, _ = session()
    return client.health()


def current_service() -> Service:
    """Which Service is loaded right now."""
    _, manager = session()
    return manager.current


def free_models() -> None:
    """Manually unload everything (frees memory). Equivalent to going idle."""
    _, manager = session()
    manager.idle()


# ---------- integration toggles ----------

# Tiny TTL cache so bursts of MCP tool calls don't hammer the backend, while
# still picking up a Settings toggle within a few seconds.
_INTEGRATIONS_TTL_SEC = 5.0
_integrations_cache: tuple[float, dict[str, bool]] | None = None


def _get_integrations_cached() -> dict[str, bool]:
    global _integrations_cache
    now = time.monotonic()
    if _integrations_cache is not None:
        ts, value = _integrations_cache
        if now - ts < _INTEGRATIONS_TTL_SEC:
            return value
    client, _ = session()
    value = client.get_integrations_settings()
    _integrations_cache = (now, value)
    return value


def is_mcp_enabled() -> bool:
    """Whether the MCP integration is currently enabled in user settings."""
    return _get_integrations_cached().get("mcp_enabled", True)


# ---------- account / entitlement ----------

def _account_status_mas(state: dict) -> dict:
    """Normalize a GET /mas/entitlement payload into the unified account view."""
    if state.get("entitled"):
        product = state.get("product_id")
        return {
            "tier": "paid",
            "paid": True,
            "generations_used": None,
            "generations_limit": None,
            "generations_remaining": None,
            "plan": product,
            "expires_at": state.get("expires_at"),
            "summary": f"paid ({product})" if product else "paid",
            "raw": state,
        }
    used = int(state.get("free_used") or 0)
    limit = int(state.get("free_limit") or 0)
    remaining = max(0, limit - used)
    return {
        "tier": "free",
        "paid": False,
        "generations_used": used,
        "generations_limit": limit,
        "generations_remaining": remaining,
        "plan": None,
        "expires_at": None,
        "summary": (
            f"free tier: {remaining} of {limit} free generations remaining"
            if remaining > 0
            else f"free tier exhausted (0 of {limit} used); purchase to continue"
        ),
        "raw": state,
    }


def account_status() -> dict:
    """Normalized account state for agents deciding whether they can generate.

    Voice Studio ships from the Mac App Store: a StoreKit subscription/lifetime
    entitlement plus a one-time free-generation allowance, both read from
    GET /mas/entitlement.

    Returns one flat dict the agent can act on:
      tier: "paid" | "free"
      paid: bool (true only for a real purchase, not the free tier)
      generations_used / generations_limit / generations_remaining:
            ints on the free tier, else None (entitled)
      plan: App Store product id, when entitled
      expires_at: ISO timestamp when known
      summary: one-line human phrase
      raw: the underlying backend payload
    """
    client, _ = session()
    return _account_status_mas(client.mas_entitlement())
