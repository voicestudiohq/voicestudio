"""Enforces "one ML service active at a time".

Voice Studio bundles 4 distinct heavy ML pipelines:

    Service.TTS     - text to speech       (~3-4 GB)
    Service.CLONE   - voice cloning        (~1.5-2 GB)
    Service.DESIGN  - voice design         (~3-4 GB)
    Service.ASR     - speech recognition   (~0.5-1 GB)

Loading two simultaneously is the leading cause of OOM on machines
without a discrete GPU. The backend already handles intra-TTS swapping,
but ASR persists across TTS loads.

The manager wraps every tool call: before forwarding, it asks the
backend to switch services if the requested service is different from
the one currently resident. The backend's POST /service/switch?to=X
endpoint does the actual swap atomically; if that endpoint isn't
present (older backend), we fall back to POST /unload + lazy load.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

from .client import VoiceStudioClient
from .types import Service


class ServiceManager:
    """Tracks which Service is currently warm and switches when needed.

    Thread-safe within a single Python process - multiple MCP tool calls
    or CLI invocations from the same process share the same lock. Across
    processes the backend's own asyncio.Semaphore(1) serializes loads.
    """

    def __init__(self, client: VoiceStudioClient):
        self._client = client
        self._current: Service = Service.NONE
        self._lock = threading.Lock()
        self._switch_supported: bool | None = None  # None = unknown, True/False = probed

    @property
    def current(self) -> Service:
        return self._current

    @contextmanager
    def using(self, service: Service):
        """Ensure `service` is the active service for the duration of the block.

        Usage:
            with manager.using(Service.TTS):
                wav = client.synthesize(...)
        """
        self._switch_to(service)
        try:
            yield
        finally:
            # Don't unload eagerly - keep warm so consecutive calls to the
            # same service don't pay the load tax. Switch happens on the
            # NEXT call to using() if the target differs.
            pass

    def idle(self) -> None:
        """Free everything. Call this when shutting down or going idle."""
        with self._lock:
            try:
                self._client.unload_all()
            finally:
                self._current = Service.NONE

    def _switch_to(self, target: Service) -> None:
        if target == Service.NONE:
            self.idle()
            return
        with self._lock:
            if self._current == target:
                return
            self._do_switch(target)
            self._current = target

    def _do_switch(self, target: Service) -> None:
        """Actually evict the wrong model + warm the right one.

        Tries the new /service/switch endpoint first; on 404 falls back
        to a plain /unload (the next request will lazy-load the right
        model, which is correct but pays the load latency at request
        time instead of switch time).
        """
        if self._switch_supported is False:
            # Already learned this backend doesn't support /service/switch.
            self._client.unload_all()
            return

        result = self._client.switch_service(target.value)
        if result.get("status") == "fallback":
            self._switch_supported = False
            self._client.unload_all()
        else:
            self._switch_supported = True
