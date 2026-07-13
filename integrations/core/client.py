"""HTTP client for the Voice Studio backend.

Thin layer over httpx - keeps tools.py free of HTTP concerns. Talks to the
Voice Studio backend over its local HTTP API.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from . import auth
from .launcher import base_url

# Generation can take 30-90s on CPU; give it room.
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=180.0, write=60.0, pool=5.0)

# Header the backend checks when it was launched with VOICE_STUDIO_API_TOKEN.
TOKEN_HEADER = "X-VS-Token"


class BackendError(RuntimeError):
    """Raised when the backend returns a non-2xx response.

    `status` is the HTTP status code; `detail` is the parsed error body.
    """

    def __init__(self, status: int, detail: Any):
        self.status = status
        self.detail = detail
        super().__init__(f"backend returned {status}: {detail}")


class VoiceStudioClient:
    """Synchronous HTTP client over the local Voice Studio backend.

    Sync (not async) because both MCP and CLI consumers are simpler that
    way, and the backend already serializes generation via a semaphore -
    there's no concurrency to exploit on this side.
    """

    def __init__(
        self,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        api_token: str | None = None,
    ):
        self._http = httpx.Client(base_url=base_url(), timeout=timeout)
        # Resolved once up front; refreshed via re-discovery if a request
        # comes back 401 (token went stale because the app relaunched).
        self._token = api_token if api_token is not None else auth.resolve_token()

    def __enter__(self) -> "VoiceStudioClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # ---------- low-level helpers ----------

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send a request with the API token attached when one is known.

        A 401 means the backend requires a token we don't have (or ours went
        stale after an app relaunch), so we re-run file discovery once and
        retry once before failing with a clear error.
        """
        headers = {TOKEN_HEADER: self._token} if self._token else {}
        r = self._http.request(method, url, headers=headers, **kwargs)
        if r.status_code != 401:
            return r
        fresh = auth.discover_token()
        if fresh and fresh != self._token:
            self._token = fresh
            r = self._http.request(
                method, url, headers={TOKEN_HEADER: fresh}, **kwargs
            )
            if r.status_code != 401:
                return r
        raise BackendError(401, auth.auth_failure_message())

    def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._request("GET", url, **kwargs)

    def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._request("POST", url, **kwargs)

    def _delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._request("DELETE", url, **kwargs)

    def _check(self, r: httpx.Response) -> httpx.Response:
        if r.status_code >= 400:
            try:
                detail = r.json()
            except ValueError:
                detail = r.text[:500]
            raise BackendError(r.status_code, detail)
        return r

    # ---------- system ----------

    def health(self) -> dict[str, Any]:
        return self._check(self._get("/health")).json()

    def unload_all(self) -> dict[str, Any]:
        """Free every model from memory. Used by ServiceManager when
        switching service or going idle."""
        return self._check(self._post("/unload")).json()

    def switch_service(self, target: str) -> dict[str, Any]:
        """Atomically unload everything except `target`, then warm `target`.

        Falls back to plain /unload if the backend predates the
        /service/switch endpoint (older builds).
        """
        try:
            r = self._post("/service/switch", params={"to": target})
            if r.status_code == 404:
                # Older backend - caller should fall back to per-call unload.
                return {"status": "fallback", "current": None}
            return self._check(r).json()
        except httpx.RequestError as e:
            raise BackendError(0, str(e)) from e

    def mas_entitlement(self) -> dict[str, Any]:
        """Mac App Store entitlement + free-tier state (GET /mas/entitlement).

        Returns {entitled, product_id, expires_at, free_used, free_limit}.
        """
        return self._check(self._get("/mas/entitlement")).json()

    def get_integrations_settings(self) -> dict[str, bool]:
        """Returns {'mcp_enabled': bool, 'cli_enabled': bool}.

        Falls back to mcp_enabled=True, cli_enabled=True if the backend
        predates the endpoint (404), so older builds keep working. Other
        non-2xx responses propagate as BackendError so real failures aren't
        silently swallowed.
        """
        try:
            r = self._get("/settings/integrations")
        except httpx.RequestError as e:
            raise BackendError(0, str(e)) from e
        if r.status_code == 404:
            return {"mcp_enabled": True, "cli_enabled": True}
        data = self._check(r).json()
        return {
            "mcp_enabled": bool(data.get("mcp_enabled", True)),
            "cli_enabled": bool(data.get("cli_enabled", True)),
        }

    # ---------- voices / profiles ----------

    def list_voices(self) -> dict[str, Any]:
        return self._check(self._get("/voices")).json()

    def list_profiles(self) -> list[dict[str, Any]]:
        data = self._check(self._get("/profiles")).json()
        return data.get("profiles", [])

    def create_profile(
        self,
        name: str,
        ref_audio_path: str | Path,
        description: str = "",
        ref_text: str = "",
        language: str = "en",
    ) -> dict[str, Any]:
        path = Path(ref_audio_path)
        if not path.exists():
            raise FileNotFoundError(path)
        # Read into memory (reference clips are small) so the request body
        # can be replayed if _request retries after a stale-token 401.
        files = {"ref_audio": (path.name, path.read_bytes(), "audio/wav")}
        data = {
            "name": name,
            "description": description,
            "ref_text": ref_text,
            "language": language,
        }
        return self._check(
            self._post("/profiles", data=data, files=files)
        ).json()

    def delete_profile(self, profile_id: int) -> dict[str, Any]:
        return self._check(self._delete(f"/profiles/{profile_id}")).json()

    # ---------- generation (returns raw WAV bytes) ----------

    def synthesize(
        self,
        text: str,
        speaker: str,
        language: str = "en-us",
        instruct: str | None = None,
    ) -> bytes:
        body: dict[str, Any] = {"text": text, "speaker": speaker, "language": language}
        if instruct:
            body["instruct"] = instruct
        r = self._check(self._post("/synthesize", json=body))
        return r.content

    def synthesize_profile(
        self,
        text: str,
        profile_id: int,
        language: str = "en-us",
        instruct: str | None = None,
    ) -> bytes:
        body: dict[str, Any] = {
            "text": text,
            "profile_id": profile_id,
            "language": language,
        }
        if instruct:
            body["instruct"] = instruct
        r = self._check(self._post("/synthesize-profile", json=body))
        return r.content

    def voice_design(
        self,
        text: str,
        voice_description: str,
        language: str = "en-us",
    ) -> bytes:
        body = {
            "text": text,
            "voice_description": voice_description,
            "language": language,
        }
        r = self._check(self._post("/voice-design", json=body))
        return r.content

    def transcribe(self, audio_path: str | Path, max_seconds: float | None = None) -> str:
        path = Path(audio_path)
        if not path.exists():
            raise FileNotFoundError(path)
        # In-memory body for the same retry-safety reason as create_profile.
        files = {"audio": (path.name, path.read_bytes(), "audio/wav")}
        data = {}
        if max_seconds is not None:
            data["max_seconds"] = str(max_seconds)
        r = self._check(self._post("/transcribe", data=data, files=files))
        return r.json().get("transcript", "")

    # ---------- history / library ----------

    def list_history(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        r = self._check(
            self._get("/history", params={"limit": limit, "offset": offset})
        )
        return r.json().get("items", [])

    def download_history(self, record_id: int) -> bytes:
        return self._check(self._get(f"/history/{record_id}/download")).content

    def delete_history(self, record_id: int) -> dict[str, Any]:
        return self._check(self._delete(f"/history/{record_id}")).json()
