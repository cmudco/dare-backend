import logging
import time
from abc import ABC, abstractmethod
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from api_keys.constants import BillingModeChoice
from conversations.constants import Provider, ProviderTool, SenderType
from conversations.models import LLM, Conversation, Message
from core.integrations import ToolFetcher
from core.services.api_key_service import (
    get_chat_dispatch_credentials,
    get_provider_api_key,
)
from core.services.claude_service import ClaudeService
from core.services.code_sandbox import (
    ANTHROPIC_PROVIDER,
    OPENAI_PROVIDER,
    SandboxScope,
    sandbox_note,
    sandbox_tool,
    with_sandbox_files,
)
from core.services.custom_llm_service import CustomLLMService
from core.services.document_processor import DocumentProcessor
from core.services.dtos import (
    LLMDescriptor,
    LLMQueryChunk,
    LLMQueryRequest,
    LLMStreamEvent,
    PreparedChat,
    ResolvedDispatchCredentials,
    StreamEventKind,
)
from core.services.file_processor import FileProcessor
from core.services.gemini_service import GeminiService
from core.services.llama_service import LlamaService
from core.services.llm_helpers import (  # Database helpers; Socratic message builders; Media helpers; Standard message builders
    add_video_transcriptions_to_messages,
    build_advanced_socratic_messages,
    build_classic_socratic_messages,
    build_standard_messages,
    execute_audio_transcription,
    get_media_files_as_images,
)
from core.services.model_identity import supports_vision
from core.services.openai_service import (
    DEFAULT_IMAGE_MODEL,
    GPT_IMAGE_QUALITIES,
    GPT_IMAGE_SIZES,
    OpenAIService,
)
from core.services.provider_tool_requests import (
    REQUEST_FUNCTIONS,
    TOOL_RELEASE_ROLE,
    HeldTool,
    released_tools,
)
from files.models import File, Folder

logger = logging.getLogger(__name__)


class AIService(ABC):
    """Abstract base class for AI services."""

    # Who pays for its calls; set from the credentials it was built with.
    billing_mode: str = BillingModeChoice.WALLET

    @abstractmethod
    async def stream_chat_completion(
        self,
        messages: list,
        max_tokens: int,
        temperature: float,
        effort: Optional[str] = None,
        images: list = None,
        tools: list = None,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """Stream a completion as normalized ``LLMStreamEvent`` objects."""
        pass

    @abstractmethod
    async def get_chat_completion(
        self,
        messages: list,
        max_tokens: int,
        temperature: float,
        effort: Optional[str] = None,
        structured_spec: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Non-streaming chat completion, optionally honoring structured outputs spec."""
        pass


class LLMService:
    """Service for handling AI message generation with document context."""

    def __init__(self):
        self.document_processor = DocumentProcessor(vector_service=None)
        self.file_processor = FileProcessor()
        self.tool_fetcher = ToolFetcher()

    async def query(
        self,
        request: LLMQueryRequest,
        tools: Optional[List] = None,
    ) -> AsyncGenerator[Tuple[str, Dict], None]:
        """Generate AI response with context using DTO-based request.

        This is the main orchestrator method that delegates to specialized methods.

        Args:
            request: LLMQueryRequest containing all query parameters
            tools: Optional list of tool definitions to pass to the LLM

        Yields:
            Tuple of (chunk: str, usage: Dict) for streaming responses
        """
        try:
            llm = await self._resolve_llm(request)
            self._pending_memory_context = []
            messages = await self._build_messages_for_request(request, llm)
            all_images = await self._process_media_files(request)

            # Collect all tools (MCP + DARE + any passed externally) via ToolFetcher
            all_tools = await self.tool_fetcher.get_all_tools(request, llm, tools)

            # Capture memory context to attach to final usage
            memory_context = self._pending_memory_context

            if request.requires_audio_transcription():
                async for chunk, usage in self._execute_audio_transcription(
                    request, llm
                ):
                    if usage and memory_context:
                        usage["memory_context"] = memory_context
                    yield chunk, usage
            elif request.requires_image_generation():
                async for chunk, usage in self._execute_image_generation(
                    request, llm, all_images
                ):
                    if usage and memory_context:
                        usage["memory_context"] = memory_context
                    yield chunk, usage
            else:
                async for chunk, usage in self._execute_llm_completion(
                    request,
                    llm,
                    messages,
                    all_images,
                    tools=all_tools if all_tools else None,
                ):
                    if usage and memory_context:
                        usage["memory_context"] = memory_context
                    yield chunk, usage

        except Exception as e:
            yield f"Error: {str(e)}", None

    # ========== Tool-Loop Seams ==========

    async def prepare_chat(
        self,
        request: LLMQueryRequest,
        messages: Optional[List[Dict[str, Any]]] = None,
    ) -> PreparedChat:
        """Build everything a tool loop needs, exactly once per turn.

        Runs the full prompt build (system, context, RAG pre-injection,
        history, current message), media processing, tool resolution and
        provider dispatch. The loop then appends tool turns to the returned
        messages and calls :meth:`stream_round` per round — the prompt is
        never rebuilt.

        Args:
            request: LLMQueryRequest for the turn.
            messages: A host-built prompt (system, history, current message)
                that replaces the chat prompt build; the host owns its context.

        Returns:
            PreparedChat ready for round streaming.
        """
        llm = await self._resolve_llm(request)
        # Resolved before the prompt build: whether the provider can run the
        # sandbox decides if full-text files are inlined or uploaded.
        ai_service = await self._get_ai_service(
            llm,
            request.user,
            bot_id=request.bot_id,
            litellm_model_ref=request.litellm_model_ref,
        )
        sandbox_scope = (
            await self._sandbox_scope(request, ai_service)
            if request.requires_code_sandbox()
            else None
        )
        self._pending_memory_context = []
        self._pending_context_trace = None
        if messages is None:
            messages = await self._build_messages_for_request(
                request, llm, code_sandbox=sandbox_scope
            )
        context_trace = self._pending_context_trace

        media_start = time.monotonic()
        all_images = await self._process_media_files(request)

        if all_images:
            messages = await add_video_transcriptions_to_messages(
                all_images, messages, request.user
            )
            # Attached here, once: the loop adds notes as user turns, and an image
            # that moved to one would change what Claude's thinking is bound to.
            messages = ai_service.attach_images(messages, all_images)
        media_ms = int((time.monotonic() - media_start) * 1000)

        tools_start = time.monotonic()
        all_tools = await self.tool_fetcher.get_all_tools(request, llm, None)
        llm_tools = self._append_web_tools(request, llm, all_tools, ai_service)
        if sandbox_scope:
            llm_tools = [
                *(llm_tools or []),
                sandbox_tool(sandbox_scope),
            ]
        held_tools = await self._held_tools(request, llm, ai_service)
        tools_ms = int((time.monotonic() - tools_start) * 1000)

        # Media processing and tool resolution happen here rather than in the
        # message builder, so their stages append to the builder's trace.
        if context_trace:
            if all_images:
                context_trace["stages"].append(
                    {"kind": "media", "ms": media_ms, "count": len(all_images)}
                )
            if llm_tools:
                context_trace["stages"].append(
                    {"kind": "tools", "ms": tools_ms, "count": len(llm_tools)}
                )
            context_trace["totalMs"] += media_ms + tools_ms

        return PreparedChat(
            messages=messages,
            tools=[
                *(llm_tools or []),
                *(REQUEST_FUNCTIONS[tool] for tool in held_tools),
            ]
            or None,
            held_tools=held_tools,
            ai_service=ai_service,
            generation=request.generation,
            memory_context=self._pending_memory_context,
            llm=llm,
            context_trace=context_trace,
        )

    async def stream_round(
        self,
        prepared: PreparedChat,
        messages: List[Dict],
        tools: Optional[List[Dict]],
        allow_tool_calls: bool = True,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """Stream one model call of a tool loop as typed events.

        Args:
            prepared: The turn's PreparedChat.
            messages: Current message list (round 1 messages plus any
                appended tool turns).
            tools: The turn's tools, the same on every round.
            allow_tool_calls: False on the forced final round, which must
                answer in text.

        Yields:
            LLMStreamEvent
        """
        messages, tools = self._offer_released_tools(
            prepared.ai_service, messages, tools
        )
        async for event in prepared.ai_service.stream_chat_completion(
            messages,
            prepared.generation.max_tokens,
            prepared.generation.temperature,
            effort=prepared.generation.effort,
            tools=tools,
            allow_tool_calls=allow_tool_calls,
        ):
            yield event

    # ========== Query Orchestration Methods ==========

    async def _resolve_llm(self, request: LLMQueryRequest) -> LLM:
        """Resolve the LLM model to use for this request.

        Args:
            request: LLMQueryRequest containing optional LLM

        Returns:
            LLM model instance

        Raises:
            ValueError: If no LLM is found
        """
        llm = request.llm or LLM.objects.filter(is_active=True).first()
        if not llm:
            raise ValueError("No active LLM found")
        return llm

    @staticmethod
    async def _sandbox_scope(
        request: LLMQueryRequest, ai_service: Any
    ) -> Optional[SandboxScope]:
        """The provider sandbox and the chat's files that may enter it, or None
        when this model has none.

        Only OpenAI and Anthropic called directly run one; a LiteLLM route is a
        CustomLLMService, and Claude on Vertex has no Files API to load it.
        """
        if isinstance(ai_service, OpenAIService) and ai_service.base_url is None:
            provider = OPENAI_PROVIDER
        elif isinstance(ai_service, ClaudeService) and ai_service.supports_code_sandbox:
            provider = ANTHROPIC_PROVIDER
        else:
            return None
        owner_ids = request.file_owner_ids
        if not owner_ids:
            return None
        return await with_sandbox_files(
            SandboxScope(provider, owner_ids),
            request.context.file_ids,
            request.context.embedding_ids,
        )

    async def _build_messages_for_request(
        self,
        request: LLMQueryRequest,
        llm: LLM,
        code_sandbox: Optional[SandboxScope] = None,
    ) -> List[Dict[str, str]]:
        """Build messages array based on request type (Socratic vs Standard).

        Args:
            request: LLMQueryRequest containing message and context
            llm: Resolved LLM model

        Returns:
            List of message dictionaries for LLM
        """
        is_socratic = request.is_socratic_mode()
        logger.info(
            f"[LLMService] Building messages: "
            f"socratic_mode={is_socratic}, "
            f"socratic.enabled={request.socratic.enabled}, "
            f"is_advanced={request.is_advanced_mode()}"
        )

        if is_socratic:
            return await self._build_socratic_mode_messages(request)
        else:
            # A gateway model has no catalog row, so its family name decides.
            return await self._build_standard_messages(
                request,
                code_sandbox,
                supports_vision=(
                    llm.supports_vision if llm.pk else supports_vision(llm.identifier)
                ),
            )

    async def _build_socratic_mode_messages(
        self, request: LLMQueryRequest
    ) -> List[Dict[str, str]]:
        """Build messages for Socratic teaching mode.

        Args:
            request: LLMQueryRequest with Socratic config

        Returns:
            List of message dictionaries
        """
        if request.is_advanced_mode():
            result = await build_advanced_socratic_messages(
                request, self.document_processor
            )
        else:
            result = await build_classic_socratic_messages(
                request, self.document_processor
            )
        self._pending_context_trace = result.context_trace
        return result.messages

    async def _build_standard_messages(
        self,
        request: LLMQueryRequest,
        code_sandbox: Optional[SandboxScope] = None,
        supports_vision: bool = False,
    ) -> List[Dict[str, str]]:
        """Build messages for standard (non-Socratic) mode."""
        result = await build_standard_messages(
            request,
            self.document_processor,
            self.file_processor,
            code_sandbox=code_sandbox,
            supports_vision=supports_vision,
        )
        # Store memory context for inclusion in final usage data
        self._pending_memory_context = result.memory_context
        self._pending_context_trace = result.context_trace
        return result.messages

    async def _process_media_files(self, request: LLMQueryRequest) -> List[Dict]:
        """Process and combine all media files (images and videos).

        Args:
            request: LLMQueryRequest with media config

        Returns:
            List of processed image dictionaries (images and videos combined)
        """
        # Skip processing media as images if this is an audio transcription request
        # Audio files should only be processed by the transcription service
        if request.requires_audio_transcription():
            return request.media.images or []

        all_images = request.media.images or []

        if request.media.media_ids:
            user_id = request.user.id if request.user else None
            if user_id:
                media_images = await get_media_files_as_images(
                    request.media.media_ids, user_id
                )
                all_images = all_images + media_images

        return all_images

    async def _execute_image_generation(
        self, request: LLMQueryRequest, llm: LLM, images: List[Dict]
    ) -> AsyncGenerator[Tuple[str, Dict], None]:
        """Execute image generation request.

        Args:
            request: LLMQueryRequest with image generation settings
            llm: Selected LLM; a non-image model falls back to DEFAULT_IMAGE_MODEL

        Yields:
            Tuple of (chunk: str, usage: Dict)
        """
        ai_service = await self._get_ai_service(
            llm,
            request.user,
            bot_id=request.bot_id,
            litellm_model_ref=request.litellm_model_ref,
        )

        # A client still sending DALL-E era values gets the model's own choice.
        settings = request.generation.image_generation_settings or {}
        size = settings.get("size")
        quality = settings.get("quality")

        async for chunk, usage in ai_service.generate_image(
            prompt=request.message,
            model=llm.identifier if llm.is_image_generator else DEFAULT_IMAGE_MODEL,
            size=size if size in GPT_IMAGE_SIZES else "auto",
            quality=quality if quality in GPT_IMAGE_QUALITIES else "auto",
            images=images,
        ):
            if usage:
                usage["billing_mode"] = ai_service.billing_mode
            yield chunk, usage

    async def _execute_audio_transcription(
        self, request: LLMQueryRequest, llm: LLM
    ) -> AsyncGenerator[Tuple[str, Dict], None]:
        """Execute audio transcription with streaming support."""
        async for chunk, usage in execute_audio_transcription(
            request.context.media_ids,
            request.file_owner_ids,
            llm.identifier,
            request.user,
            request.generation.audio_transcription_settings,
        ):
            yield chunk, usage

    async def _execute_llm_completion(
        self,
        request: LLMQueryRequest,
        llm: LLM,
        messages: List[Dict[str, str]],
        all_images: List[Dict],
        tools: Optional[List] = None,
    ) -> AsyncGenerator[Tuple[str, Dict], None]:
        """Execute LLM completion (streaming or structured).

        Args:
            request: LLMQueryRequest with generation config
            llm: Resolved LLM model
            messages: Built messages array
            all_images: Processed media files

        Yields:
            Tuple of (chunk: str, usage: Dict)
        """
        if all_images:
            messages = await add_video_transcriptions_to_messages(
                all_images, messages, request.user
            )

        ai_service = await self._get_ai_service(
            llm,
            request.user,
            bot_id=request.bot_id,
            litellm_model_ref=request.litellm_model_ref,
        )

        llm_tools = self._append_web_tools(request, llm, tools, ai_service)

        if request.generation.structured_spec:
            # Structured output (non-streaming)
            logger.info(
                f"[LLMService] Using structured output with provider: {llm.provider}, "
                f"model: {llm.identifier}, spec: {request.generation.structured_spec}"
            )
            text = await ai_service.get_chat_completion(
                messages,
                request.generation.max_tokens,
                request.generation.temperature,
                request.generation.effort,
                structured_spec=request.generation.structured_spec,
            )
            logger.info(
                f"[LLMService] Structured output response received: {len(text)} chars"
            )
            yield text, None
        else:
            # Standard streaming completion, downgraded to the legacy
            # (chunk, usage) contract that query() consumers expect.
            event_stream = ai_service.stream_chat_completion(
                messages,
                request.generation.max_tokens,
                request.generation.temperature,
                effort=request.generation.effort,
                images=all_images,
                tools=llm_tools,
            )
            async for chunk, usage in self._stream_legacy_chunks(
                event_stream, ai_service.billing_mode
            ):
                yield chunk, usage

    @staticmethod
    async def _stream_legacy_chunks(
        event_stream: AsyncGenerator[LLMStreamEvent, None],
        billing_mode: str,
    ) -> AsyncGenerator[Tuple[str, Optional[Dict]], None]:
        """Downgrade a typed event stream to the legacy (chunk, usage) contract.

        Text deltas pass through as chunks; completed tool calls are folded
        into the next usage frame under ``usage["tool_calls"]`` (with a final
        synthetic frame if no usage frame follows them) — exactly the shape
        pre-event consumers of ``query()`` were built against. Tool-call
        lifecycle events (start/args progress) have no legacy equivalent and
        are dropped here; consumers that want them use ``stream_round()``. A reply
        that reached its token limit is only logged.
        """
        ready_tool_calls: List[Dict[str, str]] = []
        tool_calls_delivered = False

        async for event in event_stream:
            if event.kind is StreamEventKind.TEXT_DELTA:
                yield event.text, None
            elif event.kind is StreamEventKind.OUT_OF_TOKENS:
                logger.warning("[LLMService] A reply was cut short at its token limit")
            elif event.kind is StreamEventKind.TOOL_CALL_READY and event.tool_call:
                ready_tool_calls.append(event.tool_call.to_payload_dict())
            elif event.kind is StreamEventKind.USAGE and event.usage is not None:
                usage = {**event.usage, "billing_mode": billing_mode}
                if ready_tool_calls:
                    usage["tool_calls"] = list(ready_tool_calls)
                    tool_calls_delivered = True
                yield "", usage

        if ready_tool_calls and not tool_calls_delivered:
            yield "", {"tool_calls": ready_tool_calls}

    # ========== End Query Orchestration Methods ==========

    async def _get_ai_service(
        self,
        llm: LLM,
        user=None,
        *,
        bot_id: Optional[int] = None,
        litellm_model_ref: Optional[str] = None,
    ) -> AIService:
        """Build the AI service that will dispatch this call.

        Credentials come from ``get_chat_dispatch_credentials``: a LiteLLM
        model is sent through the key in ``litellm_model_ref``, a bot turn is
        paid as the bot router decides, and anything else through the user's
        active wallet. A LiteLLM route goes through ``CustomLLMService`` with the
        proxy ``base_url`` — LiteLLM is OpenAI-compatible whatever vendor is
        behind it. Without a user or bot, the system key pays (DARE only).

        Args:
            llm: The LLM model to use. May be a real DB row or an unsaved stub
                materialized from a synthetic LiteLLM descriptor.
            user: Optional user instance for wallet-aware credential resolution.
            bot_id: Socratic bot the call belongs to, if any.
            litellm_model_ref: Picker id when ``llm`` is a LiteLLM stub.
        """
        if user or bot_id is not None:
            creds = await get_chat_dispatch_credentials(
                llm.provider,
                user,
                bot_id=bot_id,
                litellm_model_ref=litellm_model_ref,
            )
        else:
            creds = ResolvedDispatchCredentials(
                api_key=await get_provider_api_key(llm.provider),
            )

        service = self._service_for(llm, creds)
        service.billing_mode = creds.billing_mode
        return service

    @staticmethod
    def _service_for(llm: LLM, creds: ResolvedDispatchCredentials) -> AIService:
        # LITELLM short-circuit: the proxy is one OpenAI-compatible endpoint
        # whatever the underlying vendor, so dispatch goes to the transport
        # built for that — never to a provider-native service, whose dialect
        # (Anthropic's output_config, Gemini's safety config) the endpoint
        # would reject as unknown arguments.
        if creds.use_litellm_proxy:
            return CustomLLMService(
                llm=llm,
                api_key=creds.api_key,
                base_url=creds.base_url,
                litellm_key_id=creds.litellm_key_id,
                gateway_user=creds.gateway_user,
            )

        api_key = creds.api_key
        if llm.provider == Provider.OPENAI.value:
            return OpenAIService(llm=llm, api_key=api_key)
        elif llm.provider == Provider.CLAUDE.value:
            return ClaudeService(llm=llm, api_key=api_key)
        elif llm.provider == Provider.GEMINI.value:
            return GeminiService(llm=llm, api_key=api_key)
        elif llm.provider == Provider.LLAMA.value:
            return LlamaService(llm=llm, api_key=api_key)
        elif llm.provider == Provider.CUSTOM.value:
            return CustomLLMService(llm=llm, api_key=api_key)
        return ClaudeService(llm=llm, api_key=api_key)

    async def _held_tools(
        self, request: LLMQueryRequest, llm: LLM, ai_service: Any
    ) -> Dict[str, HeldTool]:
        """The provider tools the turn keeps back, as far as this model has them."""
        held: Dict[str, HeldTool] = {}
        for tool in request.generation.held_tools:
            if tool == ProviderTool.CODE_SANDBOX:
                if scope := await self._sandbox_scope(request, ai_service):
                    held[tool] = HeldTool(
                        sandbox_tool(scope),
                        guidance=sandbox_note(scope.file_names, scope.provider),
                    )
            elif definitions := self._held_web_tools(tool, llm, ai_service):
                held[tool] = HeldTool(definitions[0])
        return held

    def _held_web_tools(self, tool: str, llm: LLM, ai_service: Any) -> list:
        """The model's own web search or web fetch. Through a gateway only some
        models search, and none fetch."""
        gateway = isinstance(ai_service, CustomLLMService)
        if tool == ProviderTool.WEB_SEARCH:
            searches = not gateway or ai_service.can_search_web
            return self._get_web_search_tools(llm) if searches else []
        return [] if gateway else self._get_web_fetch_tools(llm, ai_service)

    @staticmethod
    def _offer_released_tools(
        ai_service: Any, messages: List[Dict], tools: Optional[List[Dict]]
    ) -> Tuple[List[Dict], Optional[List[Dict]]]:
        """Give the model the held tools released so far, as its provider takes them.

        Claude ties its earlier thinking to the tool list, so there the release turn
        itself brings the tool. The others get it added to their list.
        """
        released = released_tools(messages)
        if not released or (
            isinstance(ai_service, ClaudeService) and ai_service.takes_tool_releases
        ):
            return messages, tools
        return (
            [turn for turn in messages if turn["role"] != TOOL_RELEASE_ROLE],
            [*(tools or []), *released.values()],
        )

    def _append_web_tools(
        self,
        request: LLMQueryRequest,
        llm: LLM,
        tools: Optional[List[Dict]],
        ai_service: Any,
    ) -> Optional[List[Dict]]:
        """Append the enabled provider-native web tools to a turn's tool list.

        Web search and web fetch are additive capabilities: enabling
        artifacts, DARE tools, or MCP servers must never displace them, and
        vice versa. (An earlier guard added web search only when no other
        tools existed, which silently disabled search whenever artifacts
        were on.)
        """
        combined = list(tools or [])
        if request.requires_web_search():
            combined += self._get_web_search_tools(llm)
        if request.requires_web_fetch():
            combined += self._get_web_fetch_tools(llm, ai_service)
        return combined or None

    def _get_web_search_tools(self, llm: LLM) -> list:
        """Get web search tools based on the LLM provider.

        OpenAI, Claude and Gemini search natively; a custom endpoint gets a
        marker that ``CustomLLMService`` routes for LiteLLM gateways and drops
        elsewhere.
        """
        provider_tools = {
            Provider.OPENAI.value: OpenAIService.get_web_search_tool,
            Provider.CLAUDE.value: ClaudeService.get_web_search_tool,
            Provider.GEMINI.value: GeminiService.get_web_search_tool,
            Provider.CUSTOM.value: CustomLLMService.get_web_search_tool,
        }

        tool_func = provider_tools.get(llm.provider)
        return [tool_func()] if tool_func else []

    def _get_web_fetch_tools(self, llm: LLM, ai_service: Any) -> list:
        """Get provider-native web fetch tools based on the LLM provider."""
        if isinstance(ai_service, ClaudeService) and not ai_service.supports_web_fetch:
            return []
        provider_tools = {
            Provider.CLAUDE.value: ClaudeService.get_web_fetch_tool,
            Provider.GEMINI.value: GeminiService.get_web_fetch_tool,
        }

        tool_func = provider_tools.get(llm.provider)
        return [tool_func()] if tool_func else []
