"""SDK clients for Claude and Gemini.

A platform call (no key) to a provider in ``VERTEX_PROVIDERS`` goes to Vertex AI;
every other call goes to the vendor's own API with the key it was given.
"""

from typing import Optional

import anthropic
from google import genai

from conversations.constants import Provider
from core.helpers import vertex


def on_vertex(provider: str, api_key: Optional[str]) -> bool:
    return api_key is None and vertex.serves(provider)


def claude_client(api_key: Optional[str]) -> anthropic.Anthropic:
    if on_vertex(Provider.CLAUDE.value, api_key):
        return vertex.claude_client()
    return anthropic.Anthropic(api_key=api_key)


def async_claude_client(api_key: Optional[str]) -> anthropic.AsyncAnthropic:
    if on_vertex(Provider.CLAUDE.value, api_key):
        return vertex.async_claude_client()
    return anthropic.AsyncAnthropic(api_key=api_key)


def claude_model(identifier: str, api_key: Optional[str]) -> str:
    if on_vertex(Provider.CLAUDE.value, api_key):
        return vertex.claude_model(identifier)
    return identifier


def gemini_client(api_key: Optional[str]) -> genai.Client:
    if on_vertex(Provider.GEMINI.value, api_key):
        return vertex.gemini_client()
    return genai.Client(api_key=api_key)
