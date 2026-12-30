"""Tool-call DTOs shared by the streaming layer and the tool loop."""

import json
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ToolCallRequest:
    """A complete tool call emitted by the model.

    Attributes:
        id: Provider-assigned call id. Empty for providers that do not
            assign ids (Gemini); the tool loop synthesizes one before the
            call is exposed anywhere.
        name: Tool function name (MCP tools keep their ``server__tool`` form).
        arguments: Raw JSON string of the call arguments, exactly as the
            provider streamed it.
        thought_signature: Base64 signature Gemini 3.x attaches to function
            calls. It MUST be echoed back on the function_call part when the
            turn is replayed in the next round, or Gemini rejects the request.
            None for every other provider.
        cut_off: The reply reached its token limit while this call was written, or
            right after it.
    """

    id: str
    name: str
    arguments: str
    thought_signature: Optional[str] = None
    cut_off: bool = False

    @property
    def parsed_arguments(self) -> Optional[Dict[str, Any]]:
        """None when nobody can read them as an object. No text at all means that there
        are none, unless the call was cut off before the first one."""
        if not self.arguments:
            return None if self.cut_off else {}
        try:
            parsed = json.loads(self.arguments)
        except ValueError:
            return None
        if parsed is None:
            return {}
        return parsed if isinstance(parsed, dict) else None

    def to_payload_dict(self) -> Dict[str, str]:
        """Legacy dict shape consumed by the tool handlers."""
        return {"id": self.id, "name": self.name, "arguments": self.arguments}

    def with_id(self, new_id: str) -> "ToolCallRequest":
        return replace(self, id=new_id)


@dataclass(frozen=True)
class ToolCallResult:
    """Outcome of executing one tool call.

    ``content`` is the text the model sees in the ``role:"tool"`` turn;
    ``raw_result`` keeps the executor's original payload for persistence
    and FE events.
    """

    tool_call_id: str
    tool_name: str
    origin: str  # conversations.constants.ToolCallOrigin value
    server_slug: str
    content: str
    is_error: bool = False
    raw_result: Optional[Dict[str, Any]] = None
    made: bool = False  # the user has something to look at now


@dataclass(frozen=True)
class ToolLoopConfig:
    """Bounds for the tool loop.

    After ``max_rounds`` tool rounds, or once ``max_tool_calls`` calls have
    run (a round can hold several parallel calls), tools are withdrawn and
    the next call must answer in text.
    """

    max_rounds: int
    max_tool_calls: Optional[int] = None
