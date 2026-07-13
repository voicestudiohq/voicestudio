"""Shared types used by client, service_manager, tools, and the integrations.

Service is the single source of truth for the "one ML pipeline at a time"
constraint. Every endpoint that touches a heavy model maps to exactly one
Service value; the manager uses that mapping to decide when to switch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Service(str, Enum):
    """Distinct ML pipelines in the Voice Studio backend.

    Only one of these may be resident in memory at any given time.
    NONE means no model is loaded (idle / freshly started).
    """

    TTS = "tts"          # /synthesize           - text to speech
    CLONE = "clone"      # /voice-clone, /synthesize-profile - voice cloning
    DESIGN = "design"    # /voice-design         - voice design
    ASR = "asr"          # /transcribe           - speech recognition
    NONE = "none"        # nothing loaded


@dataclass(frozen=True)
class Voice:
    """A built-in or user-saved voice."""

    id: str
    name: str
    language: str
    description: str = ""
    is_custom: bool = False
    is_favorite: bool = False


@dataclass(frozen=True)
class Profile:
    """A user-saved cloned-voice profile."""

    id: int
    name: str
    description: str
    language: str
    ref_text: str
    audio_duration: float | None = None


@dataclass
class GenerateResult:
    """Output of any audio-producing tool.

    audio_path is local on disk (the backend wrote a copy to the data dir).
    audio_bytes is the raw WAV (callers can stream it without re-reading).
    """

    audio_path: str | None
    audio_bytes: bytes
    duration_sec: float | None = None
    record_id: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HistoryItem:
    """One row from /history."""

    id: int
    text: str
    voice: str
    language: str
    file_path: str
    created_at: str
    duration_sec: float | None = None
    kind: str = "speech"  # "speech" | "clone"
