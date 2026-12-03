import re
from typing import Optional

import anthropic
from google import genai
from google.oauth2 import service_account

from config import env

VERTEX_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
_DATED_CLAUDE = re.compile(r"-(\d{8})$")


def serves(provider: str) -> bool:
    """Whether the deployment's own calls to this provider go through Vertex AI."""
    return provider in env.VERTEX_PROVIDERS


def claude_model(identifier: str) -> str:
    """Vertex names Claude models before 4.6 with ``@date`` (``claude-haiku-4-5@20251001``);
    later ones keep the Anthropic id."""
    return _DATED_CLAUDE.sub(r"@\1", identifier)


def _credentials() -> Optional[service_account.Credentials]:
    # None lets the SDKs fall back to Application Default Credentials.
    if not env.GOOGLE_APPLICATION_CREDENTIALS:
        return None
    return service_account.Credentials.from_service_account_file(
        env.GOOGLE_APPLICATION_CREDENTIALS, scopes=VERTEX_SCOPES
    )


def gemini_client(location: Optional[str] = None) -> genai.Client:
    return genai.Client(
        vertexai=True,
        project=env.GOOGLE_CLOUD_PROJECT,
        location=location or env.VERTEX_CHAT_LOCATION,
        credentials=_credentials(),
    )


def claude_client() -> anthropic.AnthropicVertex:
    return anthropic.AnthropicVertex(
        project_id=env.GOOGLE_CLOUD_PROJECT,
        region=env.VERTEX_CHAT_LOCATION,
        credentials=_credentials(),
    )


def async_claude_client() -> anthropic.AsyncAnthropicVertex:
    return anthropic.AsyncAnthropicVertex(
        project_id=env.GOOGLE_CLOUD_PROJECT,
        region=env.VERTEX_CHAT_LOCATION,
        credentials=_credentials(),
    )
