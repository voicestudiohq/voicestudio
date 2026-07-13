"""Voice Studio integrations - shared core layer.

Both the MCP server and the CLI wrap this module. Owns the HTTP client,
auto-launch, service-exclusivity manager, and high-level tool functions.
"""

from .types import Service, Voice, Profile, GenerateResult, HistoryItem
from .client import VoiceStudioClient
from .launcher import ensure_running, BACKEND_PORT
from .service_manager import ServiceManager
from . import tools

__all__ = [
    "Service",
    "Voice",
    "Profile",
    "GenerateResult",
    "HistoryItem",
    "VoiceStudioClient",
    "ensure_running",
    "BACKEND_PORT",
    "ServiceManager",
    "tools",
]
