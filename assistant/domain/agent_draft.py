"""A model-written agent setup inside a create_agent action.

The assistant offers one to three models, each with a sentence on why it
suits the user's task, whether (and why) to search the web, other tools to
turn on, and optionally one of the user's own prompts it found for the task;
the user picks one of the models when applying. Whether the models and prompt
are the user's to use, and the models can use the tools, is checked by the
proposal service.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from assistant.constants import AGENT_DESCRIPTION_MAX_LENGTH, AGENT_REASON_MAX_LENGTH


@dataclass(frozen=True)
class ModelOffer:
    model_ref: str
    why: str


@dataclass(frozen=True)
class PromptSuggestion:
    prompt_id: int
    why: str


@dataclass(frozen=True)
class AgentDraft:
    description: str
    offers: Tuple[ModelOffer, ...]
    enable_web_search: bool
    web_search_why: str
    tools: Tuple[str, ...]
    prompt: Optional[PromptSuggestion]

    @property
    def model_refs(self) -> Tuple[str, ...]:
        return tuple(offer.model_ref for offer in self.offers)


def parse_agent_draft(raw: Dict[str, Any]) -> AgentDraft:
    """The draft, from arguments whose form the tool's schema has checked."""
    offers = {
        option["model_ref"]: ModelOffer(
            option["model_ref"], _short(option["why"], AGENT_REASON_MAX_LENGTH)
        )
        for option in reversed(raw["options"])
    }
    searches = raw["enable_web_search"]
    return AgentDraft(
        description=_short(raw.get("description", ""), AGENT_DESCRIPTION_MAX_LENGTH),
        offers=tuple(reversed(offers.values())),
        enable_web_search=searches,
        web_search_why=(
            _short(raw.get("web_search_why", ""), AGENT_REASON_MAX_LENGTH)
            if searches
            else ""
        ),
        tools=tuple(dict.fromkeys(raw.get("tools", ()))),
        prompt=_prompt(raw.get("prompt")),
    )


def _short(text: str, length: int) -> str:
    return text.strip()[:length]


def _prompt(raw: Optional[Dict[str, Any]]) -> Optional[PromptSuggestion]:
    """The suggested prompt, or None; models that fill every field send a zero
    id or a blank reason when they found none."""
    if not raw or raw["prompt_id"] <= 0 or not raw["why"].strip():
        return None
    return PromptSuggestion(
        raw["prompt_id"], _short(raw["why"], AGENT_REASON_MAX_LENGTH)
    )
