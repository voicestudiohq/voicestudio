"""Voice Studio MCP server - thin wrapper over `core.tools`.

Exposes 12 tools an agent can call to drive Voice Studio: text-to-speech,
voice cloning, voice design, transcription, and library management. Every
tool is a near-direct passthrough to a function in
`core.tools`; the heavy lifting (auto-launching the desktop app, switching
which ML model is resident, persisting WAVs to disk) lives there.

The server also ships its own usage guidance so a connected agent knows how
to use Voice Studio *well*, not just which tools exist: the tool descriptions
carry the call-time judgment (cold-start cost, batch-by-service), and the
full recipes/gotchas playbook is exposed as an MCP
resource (`voicestudio://guide`) and a prompt (`voicestudio_guide`). No extra
install is needed on the client side - it travels with the connection.

Audio is NEVER returned inline. Generated WAVs can be 500KB-5MB; we return
the absolute file path plus a one-line summary. Agents can read or play
the file from the path if they need to.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    GetPromptResult,
    Prompt,
    PromptMessage,
    Resource,
    TextContent,
    Tool,
)
from pydantic import AnyUrl

# `core` resolves either via wheel-installed top-level package or via the
# sys.path shim in voicestudio_mcp/__init__.py for editable installs.
from core import tools as vs_tools  # type: ignore
from core.client import BackendError  # type: ignore
from core.launcher import LaunchError  # type: ignore
from core.types import GenerateResult, HistoryItem, Profile, Voice  # type: ignore

log = logging.getLogger("voicestudio_mcp")

server: Server = Server("voicestudio-mcp")


# ---------------------------------------------------------------------------
# serialization helpers
# ---------------------------------------------------------------------------

def _to_jsonable(obj: Any) -> Any:
    """Convert dataclasses / lists / Paths into something json.dumps handles."""
    if is_dataclass(obj):
        return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, list):
        return [_to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, Path):
        return str(obj)
    return obj


def _text(payload: Any) -> list[TextContent]:
    """Wrap a payload as a single TextContent block, JSON-encoded if not str."""
    if isinstance(payload, str):
        body = payload
    else:
        body = json.dumps(_to_jsonable(payload), indent=2, ensure_ascii=False, default=str)
    return [TextContent(type="text", text=body)]


def _err(msg: str) -> list[TextContent]:
    return [TextContent(type="text", text=f"Error: {msg}")]


def _summary_line(result: GenerateResult, label: str) -> str:
    duration = result.duration_sec
    if duration is None:
        # Estimate from WAV bytes: assume 24kHz mono int16 (~48 KB/s).
        # Backend uses 24kHz; this is rough but close enough for a hint.
        approx = max(0.0, len(result.audio_bytes) / 48000.0)
        dur_str = f"~{approx:.1f}s"
    else:
        dur_str = f"{duration:.1f}s"
    return f"{label} ({dur_str}) saved to {result.audio_path}"


def _result_payload(result: GenerateResult, label: str) -> dict:
    return {
        "summary": _summary_line(result, label),
        "audio_path": result.audio_path,
        "duration_sec": result.duration_sec,
        "bytes": len(result.audio_bytes),
        "record_id": result.record_id,
        "metadata": result.metadata,
    }


# ---------------------------------------------------------------------------
# tool registry - name, description, JSON schema
# ---------------------------------------------------------------------------

TOOLS: list[Tool] = [
    Tool(
        name="vs_list_voices",
        description=(
            "List every voice available in Voice Studio (built-in + your "
            "custom cloned voices). Call once and reuse the result for the "
            "conversation - the list rarely changes within a session."
        ),
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    Tool(
        name="vs_generate_speech",
        description=(
            "Generate speech from text using a built-in voice. Returns the "
            "path to a WAV file on disk. The first call after the app launches "
            "may take ~45s while it cold-starts and loads the TTS model; later "
            "calls are quick. Requires an active account (see vs_account_status)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to synthesize."},
                "voice": {
                    "type": "string",
                    "description": "Built-in voice id or name (default: Narrator).",
                    "default": "Narrator",
                },
                "language": {
                    "type": "string",
                    "description": "BCP-47-ish language code (default: en-us).",
                    "default": "en-us",
                },
                "style": {
                    "type": ["string", "null"],
                    "description": (
                        "Optional delivery instruction such as 'very happy' or "
                        "'speak in a slow whisper'."
                    ),
                    "default": None,
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_generate_with_profile",
        description=(
            "Generate speech using a saved cloned voice profile. Pass a "
            "profile_id from vs_list_voices (custom voices) or from a fresh "
            "vs_clone_voice call."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to synthesize."},
                "profile_id": {
                    "type": "integer",
                    "description": "Profile id from vs_list_voices (custom voices).",
                },
                "language": {"type": "string", "default": "en-us"},
                "style": {
                    "type": ["string", "null"],
                    "description": "Optional delivery instruction.",
                    "default": None,
                },
            },
            "required": ["text", "profile_id"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_clone_voice",
        description=(
            "Clone a voice from a reference audio recording (mp3/wav). Give it "
            "10-30s of clean single-speaker speech for a good clone; shorter "
            "samples produce flaky profiles. Returns the new profile - reuse "
            "its id with vs_generate_with_profile."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "audio_path": {
                    "type": "string",
                    "description": "Absolute path to a reference recording (mp3/wav).",
                },
                "name": {"type": "string", "description": "Display name for the profile."},
                "description": {"type": "string", "default": ""},
                "language": {
                    "type": "string",
                    "description": "Language of the reference recording.",
                    "default": "en",
                },
            },
            "required": ["audio_path", "name"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_design_voice",
        description=(
            "Generate speech with a voice CREATED from a free-form text "
            "description like 'warm British female voice, mid-30s'."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to synthesize."},
                "voice_description": {
                    "type": "string",
                    "description": "Free-form description of the desired voice.",
                },
                "language": {"type": "string", "default": "en-us"},
            },
            "required": ["text", "voice_description"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_transcribe",
        description=(
            "Transcribe an audio file using the ASR model. Only one ML model is "
            "resident at a time, so interleaving transcribe with speech "
            "calls pays a 5-15s model swap each switch - batch transcriptions "
            "together when you can."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "audio_path": {
                    "type": "string",
                    "description": "Absolute path to the audio file.",
                },
                "max_seconds": {
                    "type": ["number", "null"],
                    "description": "Optional cap on how much audio to process.",
                    "default": None,
                },
            },
            "required": ["audio_path"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_list_history",
        description="Recent audio generations from the Voice Studio library.",
        inputSchema={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 20,
                },
            },
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_download_from_history",
        description="Re-download a past generation by its history record id.",
        inputSchema={
            "type": "object",
            "properties": {
                "record_id": {"type": "integer", "description": "History row id."},
            },
            "required": ["record_id"],
            "additionalProperties": False,
        },
    ),
    Tool(
        name="vs_account_status",
        description=(
            "Report the account state you need before generating: whether the "
            "user has a paid Mac App Store purchase or is on the free tier, and "
            "how many free generations remain (generations_remaining). tier is "
            "one of paid / free. Never guess the account state - call this. On "
            "the free tier, check it before kicking off a batch so a long job "
            "does not die halfway when generations run out."
        ),
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    Tool(
        name="vs_free_models",
        description="Free all loaded ML models from memory (useful before idle periods).",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    Tool(
        name="vs_current_service",
        description="Which ML service is currently loaded (tts/clone/design/asr/none).",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    Tool(
        name="vs_mcp_enabled",
        description=(
            "Check whether the user has the MCP integration enabled in Voice "
            "Studio (Settings -> Integrations). When disabled, generation/IO "
            "tools refuse to run; read-only status tools still work."
        ),
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
]


# Tools exempted from the MCP-enabled gate. Read-only / introspection tools
# stay callable even when MCP is "off" so the agent can explain to the user
# why other tools are refusing, and free_models is a memory-pressure escape
# hatch that should never be gated.
_GATE_EXEMPT: frozenset[str] = frozenset({
    "vs_account_status",
    "vs_current_service",
    "vs_free_models",
    "vs_mcp_enabled",
})


_MCP_DISABLED_MESSAGE = (
    "MCP integration is disabled. Enable it in Voice Studio under "
    "Settings -> Integrations -> 'Enable MCP server', then retry."
)


# ---------------------------------------------------------------------------
# usage guide - the "skill", delivered through MCP. Exposed as a resource
# (voicestudio://guide) and a prompt (voicestudio_guide) so a connected agent
# can pull the recipes and gotchas without the user installing anything. The
# per-call essentials also live in the tool descriptions above; this is the
# fuller playbook for when the agent wants it.
# ---------------------------------------------------------------------------

_GUIDE_URI = "voicestudio://guide"

_GUIDE = """\
# Driving Voice Studio well

You have 12 `vs_*` tools. This is how to use them without annoying the user.

## First, orient
- Call `vs_account_status` before generating. `tier` is `paid` (no limit) or
  `free` (App Store free tier - `generations_remaining` of `generations_limit`
  left; generation fails at 0). Never guess this.
- Call `vs_list_voices` once and reuse the result for the conversation.

## Recipes
- "Make me a voiceover": list voices once, pick a fitting built-in (e.g.
  Storyteller for narration, Newscaster for clean reads), then
  `vs_generate_speech`. Return the file path it emits.
- "Clone my voice": confirm a path to 10-30s of clean speech, call
  `vs_clone_voice`, then use the returned profile id with
  `vs_generate_with_profile` for every later line.
- "Design a voice from a description": `vs_design_voice` with a free-form
  description like "warm British woman, late 30s".

## Performance gotchas
- Cold start: the first call after launch can take ~45s; later calls are fast.
- One model at a time: switching between speech / transcribe reloads a
  model (5-15s each). Batch like-with-like calls; don't interleave services.

## Access & failures
- Generation needs an active paid account or unspent free-tier generations. On
  `license_inactive` / `mas_free_limit_reached`, call `vs_account_status` and
  walk the user through purchasing in the desktop app.
- If every tool says "MCP integration is disabled", the user turned the toggle
  off. Ask them to enable it in Voice Studio → Settings → Integrations. Status
  tools (account, current service, mcp_enabled) still work meanwhile.
- Audio is returned as a file path on disk, never inline. Hand the path back.
"""


# ---------------------------------------------------------------------------
# tool dispatch - every handler runs in a worker thread because core.tools is
# blocking (HTTP + heavy generation calls).
# ---------------------------------------------------------------------------

def _dispatch_sync(name: str, args: dict) -> Any:
    """Synchronous tool dispatch. Returns the JSON-serializable payload."""
    if name == "vs_list_voices":
        voices: list[Voice] = vs_tools.list_voices()
        return {"count": len(voices), "voices": voices}

    if name == "vs_generate_speech":
        result = vs_tools.generate_speech(
            text=args["text"],
            voice=args.get("voice", "Narrator"),
            language=args.get("language", "en-us"),
            style=args.get("style"),
        )
        return _result_payload(result, "Generated speech")

    if name == "vs_generate_with_profile":
        result = vs_tools.generate_with_profile(
            text=args["text"],
            profile_id=int(args["profile_id"]),
            language=args.get("language", "en-us"),
            style=args.get("style"),
        )
        return _result_payload(result, "Generated speech (cloned voice)")

    if name == "vs_clone_voice":
        profile: Profile = vs_tools.clone_voice(
            audio_path=args["audio_path"],
            name=args["name"],
            description=args.get("description", ""),
            language=args.get("language", "en"),
        )
        return {"summary": f"Cloned voice profile #{profile.id} '{profile.name}' created.", "profile": profile}

    if name == "vs_design_voice":
        result = vs_tools.design_voice(
            text=args["text"],
            voice_description=args["voice_description"],
            language=args.get("language", "en-us"),
        )
        return _result_payload(result, "Generated speech (designed voice)")

    if name == "vs_transcribe":
        max_seconds = args.get("max_seconds")
        text = vs_tools.transcribe(
            audio_path=args["audio_path"],
            max_seconds=float(max_seconds) if max_seconds is not None else None,
        )
        return {"transcript": text, "chars": len(text)}

    if name == "vs_list_history":
        items: list[HistoryItem] = vs_tools.list_history(limit=int(args.get("limit", 20)))
        return {"count": len(items), "items": items}

    if name == "vs_download_from_history":
        path = vs_tools.download_from_history(record_id=int(args["record_id"]))
        return {
            "summary": f"Re-saved history #{args['record_id']} to {path}",
            "audio_path": str(path),
        }

    if name == "vs_account_status":
        return vs_tools.account_status()

    if name == "vs_free_models":
        vs_tools.free_models()
        return {"summary": "All ML models freed from memory."}

    if name == "vs_current_service":
        svc = vs_tools.current_service()
        return {"service": svc.value if hasattr(svc, "value") else str(svc)}

    if name == "vs_mcp_enabled":
        enabled = vs_tools.is_mcp_enabled()
        return {
            "enabled": enabled,
            "summary": (
                "MCP integration is enabled."
                if enabled
                else "MCP integration is disabled in Voice Studio Settings."
            ),
        }

    raise ValueError(f"unknown tool: {name}")


# ---------------------------------------------------------------------------
# MCP handlers
# ---------------------------------------------------------------------------

@server.list_tools()
async def _list_tools() -> list[Tool]:
    return TOOLS


@server.list_resources()
async def _list_resources() -> list[Resource]:
    return [
        Resource(
            uri=AnyUrl(_GUIDE_URI),
            name="Voice Studio usage guide",
            description=(
                "Recipes, timing, and gotchas for driving Voice Studio well "
                "(voiceovers, cloning, the free-tier limit)."
            ),
            mimeType="text/markdown",
        )
    ]


@server.read_resource()
async def _read_resource(uri: AnyUrl) -> str:
    if str(uri) == _GUIDE_URI:
        return _GUIDE
    raise ValueError(f"unknown resource: {uri}")


@server.list_prompts()
async def _list_prompts() -> list[Prompt]:
    return [
        Prompt(
            name="voicestudio_guide",
            description="How to drive Voice Studio well: recipes, timing, and gotchas.",
        )
    ]


@server.get_prompt()
async def _get_prompt(name: str, arguments: dict | None) -> GetPromptResult:
    if name == "voicestudio_guide":
        return GetPromptResult(
            description="Voice Studio usage guide",
            messages=[
                PromptMessage(
                    role="user",
                    content=TextContent(type="text", text=_GUIDE),
                )
            ],
        )
    raise ValueError(f"unknown prompt: {name}")


@server.call_tool()
async def _call_tool(name: str, arguments: dict | None) -> list[TextContent]:
    args = arguments or {}
    try:
        # Honor the user's Settings -> Integrations toggle. Read-only /
        # introspection tools (account status, current service, free models,
        # the check itself) stay callable so an agent can still explain the
        # situation to the user. The check runs off the event loop because
        # it may hit the backend.
        if name not in _GATE_EXEMPT:
            try:
                enabled = await asyncio.to_thread(vs_tools.is_mcp_enabled)
            except (BackendError, LaunchError):
                # If we can't reach the backend to check the toggle, fall
                # through and let the actual tool call surface the real
                # error rather than a misleading "disabled" message.
                enabled = True
            if not enabled:
                return _err(_MCP_DISABLED_MESSAGE)

        # Run blocking core.tools call off the event loop.
        payload = await asyncio.to_thread(_dispatch_sync, name, args)
    except BackendError as e:
        return _err(f"Voice Studio backend error ({e.status}): {e.detail}")
    except LaunchError as e:
        return _err(f"Could not start the Voice Studio app: {e}")
    except FileNotFoundError as e:
        return _err(f"File not found: {e}")
    except ValueError as e:
        return _err(str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("tool %s failed", name)
        return _err(f"{type(e).__name__}: {e}")

    return _text(payload)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

async def _run_async() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def run() -> None:
    """Block-run the MCP stdio server. Called by `voicestudio_mcp.main()`."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    try:
        asyncio.run(_run_async())
    except KeyboardInterrupt:
        pass
    finally:
        try:
            vs_tools.shutdown()
        except Exception:  # noqa: BLE001
            pass
