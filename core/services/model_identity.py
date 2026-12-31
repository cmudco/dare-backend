"""Model family resolution for proxy-routed model identifiers.

A LiteLLM proxy advertises models by deployment address rather than by model
identity: ``bedrock/us.anthropic.claude-opus-4-5-20251101-v1:0`` carries a
route, a region, a vendor namespace and a version alongside the model itself.
Capability lookups keyed on DARE's own identifiers never matched those
strings, so proxy-routed models fell through to permissive defaults and sent
parameters their provider rejects.

This module owns that mapping and nothing else: a raw identifier goes in, a
``ModelFamily`` (or ``None``) comes out. It performs no I/O and touches no
ORM, so both the dispatch path and the model picker can call it.

Families are only declared where they change an outcome. Anything that
resolves to ``None`` keeps the permissive defaults, which is correct for the
ordinary chat models that accept every parameter DARE sends.
"""

import re
from dataclasses import dataclass
from typing import Optional, Tuple

# Ordered rewrites that reduce a deployment address to a model identity. Each
# applies at most once; order matters, since later patterns assume the
# prefixes are already gone. The vendor namespace becomes a hyphen rather
# than being deleted, because for some models it carries the only
# distinguishing token ("deepseek.r1" -> "deepseek-r1", not "r1").
_NORMALIZERS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"^[a-z0-9_]+/"), ""),
    (re.compile(r"^(?:us|eu|apac)\."), ""),
    (re.compile(r"^wine-"), ""),
    (
        re.compile(
            r"^(anthropic|openai|meta|google|deepseek|qwen|mistral|amazon|cohere)\."
        ),
        r"\1-",
    ),
    (re.compile(r"-v\d+(?::\d+)?$"), ""),
    (re.compile(r"-\d{8}$"), ""),
)

# Tier and channel variants of one model — gpt-5.6 sol/terra/luna — share a
# capability profile but are priced separately, so this suffix is removed for
# family matching and kept for price lookup.
_TIER_SUFFIX = re.compile(r"-(?:sol|terra|luna|preview)$")


_VENDOR_PREFIX = re.compile(
    r"^(?:anthropic|meta|google|deepseek|qwen|mistral|amazon|cohere|openai)-"
)


@dataclass(frozen=True)
class ModelFamily:
    """Capability profile shared by every deployment of one model family."""

    key: str
    patterns: Tuple[re.Pattern, ...]
    is_reasoning: bool = False
    supports_temperature: bool = True
    supports_effort: bool = False
    supports_adaptive_thinking: bool = False
    # Declared where it is less than a chat that makes things asks for.
    max_output_tokens: Optional[int] = None


FAMILIES: Tuple[ModelFamily, ...] = (
    ModelFamily(
        key="gpt-5-reasoning",
        patterns=(re.compile(r"(?:^|-)gpt-[56](?:[.-]|$)"),),
        is_reasoning=True,
        supports_temperature=False,
    ),
    ModelFamily(
        key="openai-o-series",
        patterns=(re.compile(r"(?:^|-)o[1-9](?:-|$)"),),
        is_reasoning=True,
        supports_temperature=False,
    ),
    ModelFamily(
        key="claude-reasoning-effort",
        patterns=(
            re.compile(
                r"(?:^|-)claude-(?:opus-4-[78]|opus-5|sonnet-5|haiku-5|fable|mythos)"
                r"(?:-|$)"
            ),
        ),
        supports_temperature=False,
        supports_effort=True,
        supports_adaptive_thinking=True,
    ),
    ModelFamily(
        key="deepseek-r1",
        patterns=(re.compile(r"(?:^|-)deepseek-r1(?:-|$)"),),
        is_reasoning=True,
        supports_temperature=False,
    ),
    ModelFamily(
        key="gpt-before-4o",
        patterns=(
            re.compile(r"(?:^|-)gpt-(?:3\.?5(?:-|$)|4(?:-turbo|-32k|-\d{4}|$))"),
        ),
        max_output_tokens=4096,
    ),
    ModelFamily(
        key="claude-3",
        patterns=(re.compile(r"(?:^|-)claude-3-(?:5-)?(?:opus|sonnet|haiku)(?:-|$)"),),
        max_output_tokens=4096,
    ),
    ModelFamily(
        key="nova-1",
        patterns=(re.compile(r"(?:^|-)nova-(?:micro|lite|pro|premier)(?:-|$)"),),
        max_output_tokens=10_000,
    ),
    # The next two only in Bedrock's own spelling: other hosts allow more.
    ModelFamily(
        key="bedrock-llama-3",
        patterns=(re.compile(r"(?:^|-)llama3-(?:2-(?:11|90)b|3-70b)-"),),
        max_output_tokens=4096,
    ),
    ModelFamily(
        key="bedrock-qwen-3",
        patterns=(re.compile(r"^qwen-qwen3-(?:32b|235b|next|vl)(?:-|$)"),),
        max_output_tokens=8000,
    ),
)


# Families whose current generations accept image input. Anything else is
# treated as text-only, so a proxy model outside these families is never
# recommended for vision work even though the user may still pick it.
_VISION_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"(?:^|-)gpt-(?:4o|4\.1|4-turbo|5|6)(?:[.-]|$)"),
    re.compile(r"(?:^|-)(?:o1|o3|o4-mini)(?:-pro)?(?:-|$)"),
    re.compile(r"(?:^|-)claude-(?:3|opus|sonnet|haiku|fable|mythos)(?:[.-]|$)"),
    re.compile(r"(?:^|-)gemini-(?:1\.5|2|3|4|helium)(?:[.-]|$)"),
    re.compile(r"(?:^|-)pixtral"),
    re.compile(r"(?:^|-)llama-?4(?:[.-]|$)"),
    re.compile(r"qwen.*-vl"),
)
_NON_VISION = re.compile(
    r"(?:^|-)(?:o1-mini|o3-mini|embedding|tts|whisper|transcribe|dall-e|image|audio"
    r"|realtime|moderation|rerank|codex|search)(?:-|$)"
)


# Gateway models that refuse a streamed request with tools, by the address as it comes:
# the limit is mostly the host's, and the reduced name no longer tells the host. The
# first three are Bedrock's own spelling ("deepseek.r1", "llama4", "-instruct-v0:2").
# Its Llama 3.1 and 4 do call tools, but not while they stream.
_WITHOUT_TOOLS: Tuple[re.Pattern, ...] = (
    re.compile(r"deepseek\.r1"),
    re.compile(r"(?:^|[-/.])llama(?:-?2|3-(?:8|70)b|3-1|3-2-[13]b|4-\w+-17b)-"),
    re.compile(r"(?:mistral-7b|mixtral-8x7b)-instruct-v0:"),
    re.compile(r"(?:^|[-/])sonar(?:-|$)"),
)


# OpenAI models that keep a prompt only up to its end and up to where it is marked. The
# ones before keep it piece by piece without a mark, and refuse a request that has one.
_KEEPS_PROMPT_BY_MARK = re.compile(r"(?:^|-)gpt-(?:5\.[6-9]|[6-9])(?:[.-]|$)")


class GatewayWebSearch:
    """How web search is requested from a LiteLLM gateway for one model family.

    Measured against the CMU gateway: GPT only searches through /v1/responses
    (chat completions rejects the tool without a function tool beside it);
    Gemini searches through chat completions' ``web_search_options`` but the
    gateway drops it whenever function tools are present.
    """

    RESPONSES = "responses"
    CHAT_OPTIONS = "chat_options"


_GATEWAY_SEARCH_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?:^|-)(?:gpt-|o[1-9](?:-|$))"), GatewayWebSearch.RESPONSES),
    (re.compile(r"(?:^|-)gemini-"), GatewayWebSearch.CHAT_OPTIONS),
)
_NON_CHAT = re.compile(
    r"(?:^|-)(?:embedding|tts|whisper|transcribe|dall-e|image|audio|realtime"
    r"|moderation|rerank)(?:-|$)"
)


def gateway_web_search(raw_identifier: str) -> Optional[str]:
    """The ``GatewayWebSearch`` route for a gateway model, or None if it cannot search."""
    canonical = normalize_identifier(raw_identifier)
    if not canonical or _NON_CHAT.search(canonical):
        return None
    for pattern, route in _GATEWAY_SEARCH_PATTERNS:
        if pattern.search(canonical):
            return route
    return None


def supports_vision(raw_identifier: str) -> bool:
    """Whether a model family is known to accept image input."""
    canonical = normalize_identifier(raw_identifier)
    if not canonical or _NON_VISION.search(canonical):
        return False
    return any(pattern.search(canonical) for pattern in _VISION_PATTERNS)


def supports_tools(raw_identifier: str) -> bool:
    """Whether a gateway model can call tools. An unknown one is trusted to: nobody
    could correct a wrong no, since these models have no row in the admin."""
    address = raw_identifier.lower()
    return not any(pattern.search(address) for pattern in _WITHOUT_TOOLS)


def keeps_prompt_by_mark(raw_identifier: str) -> bool:
    """Whether an OpenAI model has to be told how much of a prompt comes again."""
    return bool(_KEEPS_PROMPT_BY_MARK.search(normalize_identifier(raw_identifier)))


def _reduce(raw_identifier: str) -> str:
    """Strip deployment addressing, keeping the tier suffix."""
    value = (raw_identifier or "").strip().lower()
    for pattern, replacement in _NORMALIZERS:
        value = pattern.sub(replacement, value, count=1)
    return value


def normalize_identifier(raw_identifier: str) -> str:
    """Model identity for capability matching. Tier variants collapse here."""
    return _TIER_SUFFIX.sub("", _reduce(raw_identifier), count=1)


def pricing_keys(raw_identifier: str) -> Tuple[str, ...]:
    """Keys a raw identifier could match a separately-priced model under.

    The tier suffix is kept: gpt-5.6 sol, terra and luna differ by 25x in
    price, so collapsing them would bill one model at another's rate.

    A leading vendor namespace is kept too, since for some models it carries
    the only distinguishing token. DARE's own identifiers omit it, so matching
    the two sides needs the vendor-less spelling as well.
    """
    canonical = _reduce(raw_identifier)
    if not canonical:
        return ()
    stripped = _VENDOR_PREFIX.sub("", canonical, count=1)
    if stripped != canonical:
        return (canonical, stripped)
    return (canonical,)


def resolve_family(raw_identifier: str) -> Optional[ModelFamily]:
    """Return the family governing this model, or None to keep the defaults."""
    canonical = normalize_identifier(raw_identifier)
    if not canonical:
        return None
    for family in FAMILIES:
        if any(pattern.search(canonical) for pattern in family.patterns):
            return family
    return None
