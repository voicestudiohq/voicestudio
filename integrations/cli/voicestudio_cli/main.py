"""Voice Studio CLI - Typer commands.

Thin wrapper around `core.tools`. The core layer owns the HTTP client,
service-switching, and auto-launch logic; this module is purely concerned
with parsing arguments, formatting output (tables vs JSON), and surfacing
errors as friendly red text.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from core import tools  # type: ignore[import-not-found]
from core.client import BackendError  # type: ignore[import-not-found]
from core.launcher import LaunchError  # type: ignore[import-not-found]

app = typer.Typer(
    name="voicestudio",
    help="Voice Studio CLI - text-to-speech, voice cloning, voice design, "
    "and transcription from your shell.",
    no_args_is_help=True,
    add_completion=False,
)

# Two consoles so JSON output goes cleanly to stdout while diagnostics go to stderr.
out = Console()
err = Console(stderr=True)

# Module-level flag toggled by the global --json option.
_JSON_MODE = False


# ---------- decorators / helpers ----------

def _is_json() -> bool:
    return _JSON_MODE


def _print_json(payload: Any) -> None:
    out.print_json(data=payload)


def _die(msg: str, code: int = 1) -> None:
    """Print a friendly red error and exit."""
    if _is_json():
        err.print_json(data={"error": msg})
    else:
        err.print(f"[bold red]error:[/] {msg}")
    raise typer.Exit(code=code)


def _safe_call(fn, *args, spinner: str | None = None, **kwargs):
    """Run a core.tools call, catching backend / launch errors with a spinner."""
    try:
        if spinner and not _is_json() and sys.stderr.isatty():
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=err,
                transient=True,
            ) as progress:
                progress.add_task(description=spinner, total=None)
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)
    except LaunchError as e:
        _die(f"Voice Studio app could not be reached: {e}")
    except BackendError as e:
        detail = e.detail
        if isinstance(detail, dict):
            detail = detail.get("detail") or detail.get("error") or detail
        _die(f"backend error ({e.status}): {detail}")
    except FileNotFoundError as e:
        _die(f"file not found: {e}")
    except Exception as e:  # noqa: BLE001 - last-resort catch-all
        _die(f"{type(e).__name__}: {e}")


def _confirm_overwrite(path: Path, assume_yes: bool) -> None:
    """Prompt before clobbering an existing file unless --yes was passed."""
    if not path.exists():
        return
    if assume_yes:
        return
    if not sys.stdin.isatty():
        # Non-interactive without --yes: refuse silently rather than hang.
        _die(f"refusing to overwrite existing file: {path} (pass --yes to force)")
    if not typer.confirm(f"{path} exists. Overwrite?", default=False):
        raise typer.Exit(code=1)


def _write_out(audio_bytes: bytes, default_path: str | None, out_arg: Optional[Path], assume_yes: bool) -> Path:
    """Place audio at the user-chosen --out (if given) or report the default path."""
    if out_arg is not None:
        target = out_arg.expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        _confirm_overwrite(target, assume_yes)
        target.write_bytes(audio_bytes)
        return target
    # core.tools already wrote to default_path - just return its absolute form.
    if default_path is None:
        _die("backend returned no path and no --out was provided")
    return Path(default_path).resolve()


def _print_saved(path: Path) -> None:
    if _is_json():
        _print_json({"saved": str(path)})
    else:
        out.print(f"[green]saved:[/] {path}")


# ---------- global callback (--json) ----------

@app.callback()
def _root(
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON instead of pretty tables / text.",
        is_eager=True,
    ),
) -> None:
    """Voice Studio CLI - run `voicestudio <command> --help` for command help."""
    global _JSON_MODE
    _JSON_MODE = json_output


# ---------- commands ----------

@app.command()
def voices() -> None:
    """List every available voice (built-in + saved cloned profiles)."""
    items = _safe_call(tools.list_voices, spinner="Loading voices...")
    if _is_json():
        _print_json([dataclasses.asdict(v) for v in items])
        return
    table = Table(title="Voices", show_lines=False)
    table.add_column("Name", style="bold")
    table.add_column("Language")
    table.add_column("Custom?")
    table.add_column("Favorite?")
    for v in items:
        table.add_row(
            v.name,
            v.language or "-",
            "yes" if v.is_custom else "",
            "yes" if v.is_favorite else "",
        )
    out.print(table)


@app.command()
def say(
    text: str = typer.Argument(..., help="Text to speak."),
    voice: str = typer.Option("Narrator", "--voice", "-v", help="Voice name."),
    language: str = typer.Option("en-us", "--language", "-l", help="Language code."),
    style: Optional[str] = typer.Option(None, "--style", "-s", help='Delivery style, e.g. "very happy", "slow whisper".'),
    out_path: Optional[Path] = typer.Option(None, "--out", "-o", help="Write WAV here instead of the default folder."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Overwrite --out without prompting."),
) -> None:
    """Generate speech from text using a built-in voice."""
    result = _safe_call(
        tools.generate_speech,
        text=text,
        voice=voice,
        language=language,
        style=style,
        spinner="Synthesizing speech...",
    )
    path = _write_out(result.audio_bytes, result.audio_path, out_path, yes)
    _print_saved(path)


@app.command("say-with-profile")
def say_with_profile(
    text: str = typer.Argument(..., help="Text to speak."),
    profile_id: int = typer.Option(..., "--profile-id", "-p", help="ID of a saved cloned voice profile."),
    language: str = typer.Option("en-us", "--language", "-l", help="Language code."),
    style: Optional[str] = typer.Option(None, "--style", "-s", help="Delivery style instruction."),
    out_path: Optional[Path] = typer.Option(None, "--out", "-o", help="Write WAV here instead of the default folder."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Overwrite --out without prompting."),
) -> None:
    """Generate speech using a saved cloned voice profile."""
    result = _safe_call(
        tools.generate_with_profile,
        text=text,
        profile_id=profile_id,
        language=language,
        style=style,
        spinner=f"Synthesizing with profile {profile_id}...",
    )
    path = _write_out(result.audio_bytes, result.audio_path, out_path, yes)
    _print_saved(path)


@app.command()
def clone(
    audio_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True, help="Reference audio file (WAV/MP3/etc)."),
    name: str = typer.Option(..., "--name", "-n", help="Display name for the new voice profile."),
    description: str = typer.Option("", "--description", "-d", help="Optional description."),
    language: str = typer.Option("en", "--language", "-l", help="Language code (e.g. en, es, fr)."),
) -> None:
    """Create a new cloned voice profile from a reference audio file."""
    profile = _safe_call(
        tools.clone_voice,
        audio_path=audio_file,
        name=name,
        description=description,
        language=language,
        spinner="Cloning voice (transcribing reference)...",
    )
    if _is_json():
        _print_json(dataclasses.asdict(profile))
        return
    out.print(f"[green]created profile[/] [bold]#{profile.id}[/] - {profile.name}")
    if profile.ref_text:
        out.print(f"[dim]ref_text:[/] {profile.ref_text}")
    if profile.audio_duration is not None:
        out.print(f"[dim]duration:[/] {profile.audio_duration:.2f}s")


@app.command()
def profiles() -> None:
    """List saved cloned voice profiles."""
    items = _safe_call(tools.list_profiles, spinner="Loading profiles...")
    if _is_json():
        _print_json([dataclasses.asdict(p) for p in items])
        return
    table = Table(title="Voice Profiles")
    table.add_column("ID", justify="right")
    table.add_column("Name", style="bold")
    table.add_column("Language")
    table.add_column("Duration")
    table.add_column("Description")
    for p in items:
        dur = f"{p.audio_duration:.1f}s" if p.audio_duration is not None else "-"
        table.add_row(str(p.id), p.name, p.language or "-", dur, p.description or "")
    out.print(table)


@app.command()
def design(
    text: str = typer.Argument(..., help="Text to speak."),
    voice_description: str = typer.Option(..., "--as", help='Voice description, e.g. "warm British female voice, mid-30s".'),
    language: str = typer.Option("en-us", "--language", "-l", help="Language code."),
    out_path: Optional[Path] = typer.Option(None, "--out", "-o", help="Write WAV here instead of the default folder."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Overwrite --out without prompting."),
) -> None:
    """Design a voice from a description and synthesize text with it."""
    result = _safe_call(
        tools.design_voice,
        text=text,
        voice_description=voice_description,
        language=language,
        spinner="Designing voice and synthesizing...",
    )
    path = _write_out(result.audio_bytes, result.audio_path, out_path, yes)
    _print_saved(path)


@app.command()
def transcribe(
    audio_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True, help="Audio file to transcribe."),
    max_seconds: Optional[float] = typer.Option(None, "--max-seconds", "-m", help="Optional cap on transcription length."),
) -> None:
    """Transcribe an audio file. Prints the transcript to stdout."""
    transcript = _safe_call(
        tools.transcribe,
        audio_path=audio_file,
        max_seconds=max_seconds,
        spinner="Transcribing...",
    )
    if _is_json():
        _print_json({"transcript": transcript})
        return
    # Plain stdout so it pipes cleanly into other tools.
    print(transcript)


@app.command()
def history(
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=500, help="Max records to return."),
) -> None:
    """List recent generations from the library."""
    items = _safe_call(tools.list_history, limit=limit, spinner="Loading history...")
    if _is_json():
        _print_json([dataclasses.asdict(h) for h in items])
        return
    table = Table(title=f"History (last {len(items)})")
    table.add_column("ID", justify="right")
    table.add_column("Kind")
    table.add_column("Voice")
    table.add_column("Lang")
    table.add_column("Created")
    table.add_column("Text", max_width=60)
    for h in items:
        snippet = (h.text or "").replace("\n", " ")
        if len(snippet) > 60:
            snippet = snippet[:57] + "..."
        table.add_row(
            str(h.id),
            h.kind or "speech",
            h.voice or "-",
            h.language or "-",
            h.created_at or "-",
            snippet,
        )
    out.print(table)


@app.command()
def download(
    record_id: int = typer.Argument(..., help="History record ID to re-download."),
    out_path: Optional[Path] = typer.Option(None, "--out", "-o", help="Write WAV here instead of the default folder."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Overwrite --out without prompting."),
) -> None:
    """Re-download a past generation from the library."""
    if out_path is None:
        # Let core.tools pick the default location (no extra round-trip).
        path = _safe_call(
            tools.download_from_history,
            record_id=record_id,
            spinner=f"Downloading record {record_id}...",
        )
        _print_saved(Path(path).resolve())
        return
    # Custom destination - fetch bytes via the client and write them ourselves.
    # session() can raise LaunchError when the app isn't running; route it
    # through _safe_call like every other command so the user gets a clean
    # error line instead of a raw traceback.
    client, _ = _safe_call(tools.session)
    target = out_path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    _confirm_overwrite(target, yes)
    audio = _safe_call(
        client.download_history,
        record_id,
        spinner=f"Downloading record {record_id}...",
    )
    target.write_bytes(audio)
    _print_saved(target)


@app.command()
def delete(
    record_id: int = typer.Argument(..., help="History record ID to delete."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Required to actually delete."),
) -> None:
    """Delete a history record. Requires --yes to take effect."""
    if not yes:
        _die("refusing to delete without --yes")
    _safe_call(tools.delete_from_history, record_id=record_id, spinner=f"Deleting record {record_id}...")
    if _is_json():
        _print_json({"deleted": record_id})
    else:
        out.print(f"[green]deleted:[/] record {record_id}")


@app.command()
def account() -> None:
    """Print normalized account state: paid or free tier, and (free tier) how
    many free generations remain."""
    info = _safe_call(tools.account_status, spinner="Checking account...")
    if _is_json():
        _print_json(info)
        return
    table = Table(title="Account", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    for k in (
        "tier",
        "paid",
        "generations_remaining",
        "generations_used",
        "generations_limit",
        "plan",
        "expires_at",
        "summary",
    ):
        v = info.get(k)
        if v is not None:
            table.add_row(k, str(v))
    out.print(table)


@app.command()
def status() -> None:
    """Print backend health and the currently loaded ML service."""
    health = _safe_call(tools.health, spinner="Pinging backend...")
    current = _safe_call(tools.current_service)
    payload = {
        "health": health,
        "current_service": current.value,
    }
    if _is_json():
        _print_json(payload)
        return
    table = Table(title="Status", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("current_service", current.value)
    for k, v in health.items():
        table.add_row(str(k), str(v))
    out.print(table)


@app.command()
def free() -> None:
    """Manually unload all ML models (frees memory)."""
    _safe_call(tools.free_models, spinner="Unloading all models...")
    if _is_json():
        _print_json({"unloaded": True})
    else:
        out.print("[green]all models unloaded[/]")
