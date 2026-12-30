"""Search over what tools returned earlier in a chat.

A long result leaves the prompt after its own turn, so later turns stay small
and keep the same prefix. The model finds what it needs of it here.
"""

import re
from typing import Any, Dict, List

from django.db.models import QuerySet
from django.db.models.functions import Length
from rest_framework import serializers

from conversations.constants import (
    TOOL_RESULT_HISTORY_MAX_CHARS,
    UNSEARCHED_TOOLS,
    ToolCallStatus,
)
from conversations.models import Conversation, Message, MessageToolCall
from core.services.dtos import LLMQueryRequest
from core.services.model_capabilities import can_use_tools

PASSAGE_CHARS = 1200
PASSAGE_OVERLAP_CHARS = 200
MAX_PASSAGES = 5
READ_ON_CHARS = 8000

# Tools whose results are often longer than history replays. Their chats offer
# the search from the first turn, because adding a tool later empties the cache.
LONG_RESULT_TOOLS = frozenset({"search_documents"})


def _saved_results(conversation: Conversation) -> QuerySet[MessageToolCall]:
    return (
        MessageToolCall.objects.filter(
            message__conversation=conversation,
            message__is_active=True,
            message__is_deleted=False,
            status=ToolCallStatus.COMPLETED,
        )
        .exclude(tool_name__in=UNSEARCHED_TOOLS)
        .filter(model_text__gt="")
        .order_by("id")
    )


def offers_result_search(conversation: Conversation, request: LLMQueryRequest) -> bool:
    return can_use_tools(request.llm) and (
        request.requires_mcp_tools()
        or not LONG_RESULT_TOOLS.isdisjoint(request.dare_tool_slugs)
        or _saved_results(conversation)
        .annotate(chars=Length("model_text"))
        .filter(chars__gt=TOOL_RESULT_HISTORY_MAX_CHARS)
        .exists()
    )


class ToolResultSearchSerializer(serializers.Serializer):
    """The arguments as the model wrote them."""

    query = serializers.CharField(default="", allow_blank=True, allow_null=True)
    tool_call_id = serializers.CharField(default="", allow_blank=True, allow_null=True)
    offset = serializers.IntegerField(default=0, min_value=0, allow_null=True)


def search_tool_results(reply: Message, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Passages from what tools returned up to ``reply``, the answer being written:
    a regenerated one must not see the turns that came after it."""
    serializer = ToolResultSearchSerializer(data=arguments)
    if not serializer.is_valid():
        return {"success": False, "error": f"Invalid arguments: {serializer.errors}"}
    query = serializer.validated_data["query"] or ""
    tool_call_id = serializer.validated_data["tool_call_id"]
    results = _saved_results(reply.conversation).filter(
        message__created_at__lte=reply.created_at
    )
    if tool_call_id:
        results = results.filter(tool_call_id=tool_call_id)
    saved = list(results.values_list("tool_call_id", "tool_name", "model_text"))
    if not saved:
        return {"success": False, "error": "No saved tool result matches."}
    all_words = set(re.findall(r"\w+", query.lower()))
    # Short words match almost everywhere, so they count only on their own ("Q4").
    words = {word for word in all_words if len(word) > 2} or all_words
    if words:
        passages = _matching_passages(saved, words)
    elif tool_call_id:
        call_id, name, text = saved[0]
        start = serializer.validated_data["offset"] or 0
        passages = [_passage(call_id, name, text, start, start + READ_ON_CHARS)]
    else:
        return {"success": False, "error": "Pass a query or a tool_call_id."}
    return {"success": True, "query": query, "passages": passages}


def _matching_passages(saved: List[tuple], words: set) -> List[Dict[str, Any]]:
    scored = []
    for position, (call_id, name, text) in enumerate(saved):
        lowered = text.lower()
        for start in range(0, len(text), PASSAGE_CHARS):
            end = start + PASSAGE_CHARS + PASSAGE_OVERLAP_CHARS
            found = sum(word in lowered[start:end] for word in words)
            if found:
                # Among equal matches the newest result comes first.
                scored.append((-found, -position, start, end, call_id, name, text))
    scored.sort(key=lambda hit: hit[:3])
    return [
        _passage(call_id, name, text, start, end)
        for _, _, start, end, call_id, name, text in scored[:MAX_PASSAGES]
    ]


def _passage(call_id: str, name: str, text: str, start: int, end: int) -> Dict:
    return {
        "tool_call_id": call_id,
        "tool_name": name,
        "from": start,
        "of": len(text),
        "text": text[start:end],
    }
