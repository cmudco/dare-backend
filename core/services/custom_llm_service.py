"""
Custom LLM service implementation for OpenAI-compatible endpoints.

This service enables integration with custom LLM endpoints that follow the OpenAI API specification,
including LiteLLM proxy servers and other OpenAI-compatible providers.
"""

import logging
from typing import AsyncGenerator, Dict, List, Optional, Tuple, Type, TypeVar

import httpx
from asgiref.sync import sync_to_async
from django.db import DatabaseError
from openai import AsyncOpenAI
from pydantic import BaseModel

from billing.gateway_report import parse_gateway_key_report, record_gateway_key_report
from billing.litellm_transport import AsyncGatewayTransport
from conversations.models import LLM
from core.services.api_key_service import get_provider_api_key
from core.services.dtos.stream_event_dto import LLMStreamEvent
from core.services.llm_utils import (
    OpenAIErrorHandler,
    OpenAIMessageFormatter,
    OpenAIStreamProcessor,
    OpenAIUsageExtractor,
    OpenAIVisionHandler,
    SchemaTransformer,
    StreamAggregator,
)
from core.services.model_capabilities import ModelCapabilities
from core.services.model_identity import GatewayWebSearch, gateway_web_search

logger = logging.getLogger(__name__)

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)


# Every key this transport can legitimately send. AsyncOpenAI rejects an
# unknown keyword by failing the whole request, so anything outside this set is
# dropped and logged rather than taking the turn down at the provider.
OPENAI_CHAT_PARAMS = frozenset(
    {
        "model",
        "messages",
        "stream",
        "stream_options",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "reasoning_effort",
        "tools",
        "tool_choice",
        "response_format",
        "user",
        "web_search_options",
    }
)

WEB_SEARCH_TOOL = {"type": "web_search"}


class CustomLLMService:
    """Service for interacting with custom OpenAI-compatible LLM endpoints."""

    def __init__(
        self,
        llm: LLM,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        litellm_key_id: Optional[str] = None,
        gateway_user: Optional[str] = None,
    ):
        """
        Initialize Custom LLM service with OpenAI-compatible endpoint.

        Args:
            llm: LLM model instance with configuration including base_url
            api_key: Optional API key override. If not provided, uses provider key resolution
            base_url: Endpoint override. LiteLLM dispatch passes the proxy URL
                from the wallet, since a synthetic model carries no base_url
                of its own. A user may have typed it, so it is reached through
                the gateway transport; an admin sets a model's own base_url.
            litellm_key_id: LiteLLM key this call bills to; the gateway's spend
                report in each response is recorded against it.
            gateway_user: End-user id sent as the OpenAI ``user`` field so the
                gateway attributes spend per DARE user.
        """
        endpoint = base_url or llm.base_url
        if not endpoint:
            raise ValueError(
                f"Custom LLM '{llm.name}' requires a base_url to be configured. "
                "Please set the base_url field in the Django admin."
            )

        # Use provided key or fetch from provider key service
        if api_key is None:
            api_key = get_provider_api_key(llm.provider)

        self.litellm_key_id = litellm_key_id
        self.gateway_user = gateway_user
        event_hooks = (
            {"response": [self._record_gateway_report]} if litellm_key_id else {}
        )
        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url=endpoint,
            http_client=httpx.AsyncClient(
                transport=AsyncGatewayTransport() if base_url else None,
                event_hooks=event_hooks,
            ),
        )
        self.model = llm.identifier
        self.is_reasoning = llm.is_reasoning
        self.base_url = endpoint
        self.capabilities = ModelCapabilities.from_llm(llm)

        logger.info(f"Initialized CustomLLMService for {llm.name} at {endpoint}")

    async def stream_chat_completion(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 1024,
        temperature: float = 0.7,
        effort: Optional[str] = None,
        images: List[Dict] = None,
        tools: Optional[List[Dict]] = None,
        allow_tool_calls: bool = True,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """
        Stream chat completions from custom OpenAI-compatible endpoint.

        Args:
            messages: List of message dictionaries with 'role' and 'content'
            max_tokens: Maximum number of tokens to generate
            temperature: Controls randomness (0.0 to 1.0)
            images: List of image dicts for vision support (if supported by endpoint)
            tools: Optional tools list (not commonly supported by custom endpoints)

        Yields:
            LLMStreamEvent
        """
        try:
            prepared_messages = self._prepare_messages(messages, images)
            search = self._web_search_route(tools)
            function_tools = [t for t in tools or [] if t != WEB_SEARCH_TOOL] or None

            if search == GatewayWebSearch.RESPONSES:
                response = await self._stream_responses(
                    prepared_messages,
                    max_tokens,
                    temperature,
                    tools,
                    allow_tool_calls,
                )
                processor = OpenAIStreamProcessor.process_responses_api_stream
            else:
                response = await self._stream_chat_completions(
                    prepared_messages,
                    max_tokens,
                    temperature,
                    effort,
                    function_tools,
                    web_search=search == GatewayWebSearch.CHAT_OPTIONS,
                    allow_tool_calls=allow_tool_calls,
                )
                processor = OpenAIStreamProcessor.process_chat_completion_stream

            async for event in processor(response):
                yield event

        except Exception as e:
            logger.exception(f"Custom LLM streaming error for {self.base_url}")
            error_message = OpenAIErrorHandler.format_error(e)
            yield LLMStreamEvent.provider_failure(error_message)

    async def get_chat_completion(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 1024,
        temperature: float = 0.7,
        effort: Optional[str] = None,
        structured_spec: Optional[Dict] = None,
    ) -> str:
        """
        Get a complete (non-streaming) chat completion.

        Note: Structured outputs may not be supported by all custom endpoints.

        Args:
            messages: List of message dictionaries
            max_tokens: Maximum number of tokens to generate
            temperature: Controls randomness (0.0 to 1.0)
            structured_spec: Optional schema specification (may not be supported)

        Returns:
            Complete generated response text
        """
        if structured_spec:
            return await self._get_structured_completion(
                messages, structured_spec, max_tokens
            )

        stream = self.stream_chat_completion(messages, max_tokens, temperature, effort)
        return await StreamAggregator.aggregate_stream(stream)

    async def _get_structured_completion(
        self,
        messages: List[Dict],
        structured_spec: Dict,
        max_tokens: int,
    ) -> str:
        """Structured output over the OpenAI-compatible ``response_format``.

        Workflow routing depends on this: without it a router node behind a
        proxy would receive prose where it expects JSON.
        """
        response_format = SchemaTransformer.transform_for_openai(structured_spec)
        if not response_format:
            logger.warning(
                "No response_format for spec %s; falling back to streaming.",
                structured_spec,
            )
            stream = self.stream_chat_completion(messages, max_tokens)
            return await StreamAggregator.aggregate_stream(stream)

        params = {
            "model": self.model,
            "messages": messages,
            "response_format": response_format,
            **self._attribution(),
        }
        if self.is_reasoning:
            params["max_completion_tokens"] = max_tokens
        else:
            params["max_tokens"] = max_tokens
            if self.capabilities.supports_temperature:
                params["temperature"] = 0.0

        try:
            response = await self.client.chat.completions.create(
                **self._drop_unsupported(params)
            )
            return SchemaTransformer.extract_field_value(response, structured_spec)
        except Exception as e:
            logger.error("Structured output failed: %s", e, exc_info=True)
            return f"Error: {OpenAIErrorHandler.format_error(e)}"

    async def parse_structured_output(
        self,
        messages: List[Dict[str, str]],
        response_model: Type[StructuredModel],
        max_tokens: int = 2000,
    ) -> Tuple[StructuredModel, Dict[str, int]]:
        """Return a validated Pydantic response and its token usage.

        LiteLLM exposes the OpenAI-compatible parse endpoint, so auxiliary
        jobs such as memory writing can use the same strict response contract
        as direct OpenAI calls instead of attempting to parse free-form text.
        """
        params = {
            "model": self.model,
            "messages": messages,
            "response_format": response_model,
            **self._attribution(),
        }
        if self.is_reasoning:
            params["max_completion_tokens"] = max_tokens
        else:
            params["max_tokens"] = max_tokens
            if self.capabilities.supports_temperature:
                params["temperature"] = 0.0

        response = await self.client.chat.completions.parse(
            **self._drop_unsupported(params)
        )
        parsed = response.choices[0].message.parsed
        if parsed is None:
            raise ValueError("Empty structured response from custom LLM")

        usage = OpenAIUsageExtractor.extract_from_chat_completion(response) or {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }
        return parsed, usage

    async def close(self) -> None:
        """Close the OpenAI-compatible client and its HTTP connection pool."""
        try:
            await self.client.close()
        except Exception:
            logger.exception("[Custom LLM] Failed to close async client")

    # ==================== Private Methods ====================

    def _attribution(self) -> Dict[str, str]:
        return {"user": self.gateway_user} if self.gateway_user else {}

    async def _record_gateway_report(self, response: httpx.Response) -> None:
        report = parse_gateway_key_report(response.headers)
        if report is None:
            return
        try:
            await sync_to_async(record_gateway_key_report)(self.litellm_key_id, report)
        except DatabaseError:
            # The call has already been paid for; losing one reconciliation
            # sample must not fail the user's reply.
            logger.exception(
                "Could not record gateway spend for LiteLLM key %s", self.litellm_key_id
            )

    def _prepare_messages(
        self, messages: List[Dict], images: Optional[List[Dict]]
    ) -> List[Dict]:
        """
        Prepare messages by adding vision content if needed.

        Args:
            messages: Original messages
            images: Optional images to add

        Returns:
            Messages with vision content added (if supported)
        """
        if not images:
            return messages

        # Vision support depends on the custom endpoint
        # Use OpenAI's vision handler format
        return OpenAIVisionHandler.add_images_to_messages(messages, images)

    @property
    def can_search_web(self) -> bool:
        return self._web_search_route([WEB_SEARCH_TOOL]) is not None

    def _web_search_route(self, tools: Optional[List[Dict]]) -> Optional[str]:
        """How this turn searches, if it asked to; only LiteLLM gateways search."""
        if not self.litellm_key_id or WEB_SEARCH_TOOL not in (tools or []):
            return None
        return gateway_web_search(self.model)

    async def _stream_responses(
        self,
        messages: List[Dict],
        max_tokens: int,
        temperature: float,
        tools: List[Dict],
        allow_tool_calls: bool = True,
    ):
        """Stream through /v1/responses, the only gateway surface where GPT searches."""
        params = {
            "model": self.model,
            "input": OpenAIMessageFormatter.format_for_responses_api(messages),
            "max_output_tokens": max_tokens,
            "tools": OpenAIMessageFormatter.format_tools_for_responses_api(tools),
            "stream": True,
            **self._attribution(),
        }
        if self.capabilities.supports_temperature:
            params["temperature"] = temperature
        if not allow_tool_calls:
            params["tool_choice"] = "none"
        return await self.client.responses.create(**params)

    async def _stream_chat_completions(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        effort: Optional[str],
        tools: Optional[List[Dict]] = None,
        web_search: bool = False,
        allow_tool_calls: bool = True,
    ):
        """
        Stream using Chat Completions API.

        Args:
            messages: Prepared messages
            max_tokens: Max tokens to generate
            temperature: Temperature setting

        Returns:
            OpenAI Chat Completions stream
        """
        kwargs = self._build_chat_completion_params(
            messages,
            max_tokens,
            temperature,
            effort,
            tools,
        )
        if web_search:
            kwargs["web_search_options"] = {}
        if "tools" in kwargs and not allow_tool_calls:
            kwargs["tool_choice"] = "none"

        return await self.client.chat.completions.create(**kwargs)

    def _build_chat_completion_params(
        self,
        messages: List[Dict],
        max_tokens: int,
        temperature: float,
        effort: Optional[str] = None,
        tools: Optional[List[Dict]] = None,
    ) -> Dict:
        """
        Build parameters for chat completion API call.

        Args:
            messages: List of messages
            max_tokens: Max tokens to generate
            temperature: Temperature setting

        Returns:
            Parameters dictionary
        """
        params = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            **self._attribution(),
        }

        # Reasoning models rename the token ceiling and reject sampling
        # controls. Generation controls are written in this transport's own
        # dialect: every service owns its shape, so an Anthropic field can
        # never reach an OpenAI-compatible endpoint.
        if self.is_reasoning:
            params["max_completion_tokens"] = max_tokens
        else:
            params["max_tokens"] = max_tokens
            if self.capabilities.supports_temperature:
                params["temperature"] = temperature

        resolved_effort = self.capabilities.resolve_effort(effort)
        if resolved_effort:
            params["reasoning_effort"] = resolved_effort

        if tools:
            params["tools"] = tools
            params["tool_choice"] = "auto"

        return self._drop_unsupported(params)

    @staticmethod
    def _drop_unsupported(params: Dict) -> Dict:
        """Strip keys this transport can't send, so one stray param can't 400."""
        unsupported = set(params) - OPENAI_CHAT_PARAMS
        if unsupported:
            logger.warning(
                "Dropping params this transport cannot send: %s",
                sorted(unsupported),
            )
            for key in unsupported:
                params.pop(key)
        return params

    # ==================== Static Methods ====================

    @staticmethod
    def get_web_search_tool() -> Dict:
        """Marker asking for web search; the gateway route is chosen per model."""
        return dict(WEB_SEARCH_TOOL)
