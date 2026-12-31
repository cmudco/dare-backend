"""
Claude LLM service implementation.

This service provides a clean, readable interface for interacting with Anthropic's
Claude models, including support for streaming, vision, web search, and structured outputs.
"""

import json
import logging
from typing import AsyncGenerator, Dict, List, Optional, Tuple

from anthropic import AsyncAnthropic

from conversations.models import LLM
from core.helpers import provider_clients
from core.services.code_sandbox import (
    ANTHROPIC_CODE_EXECUTION_TOOL,
    ANTHROPIC_CONTAINER_FEE,
    SANDBOX_TOOL_NAME,
    AnthropicSandboxFiles,
    attach_container_uploads,
    newest_user_turn,
    sandbox_marker,
)
from core.services.dtos.stream_event_dto import LLMStreamEvent
from core.services.llm_utils import (
    ClaudeErrorHandler,
    ClaudeStreamProcessor,
    ClaudeVisionHandler,
    ClaudeWebFetchTools,
    ClaudeWebSearchTools,
    MessageFormatter,
    SchemaTransformer,
    StreamAggregator,
)
from core.services.llm_utils.provider_message_converters import ClaudeMessageConverter
from core.services.model_capabilities import ModelCapabilities
from core.services.provider_tool_requests import released_tools

logger = logging.getLogger(__name__)

# https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages
TOOL_RELEASE_MODELS = (
    "claude-fable-5",
    "claude-mythos-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-haiku-5-5",
)
TOOL_RELEASE_BETA = "inline-tools-2026-09-15"
CACHEABLE_BLOCKS = ("text", "tool_result", "image", "document")


class ClaudeService:
    """Service for interacting with Anthropic's Claude models."""

    def __init__(self, llm: LLM, api_key: Optional[str]):
        """
        Initialize Claude service.

        Args:
            llm: LLM model instance with configuration
            api_key: The resolved key; None for a platform call served by Vertex AI
        """
        self.api_key = api_key
        on_vertex = provider_clients.on_vertex(llm.provider, api_key)
        # Vertex serves neither the web fetch tool nor the Files API the sandbox needs.
        self.supports_web_fetch = not on_vertex
        self.supports_code_sandbox = not on_vertex
        self._client = None
        self.model = provider_clients.claude_model(llm.identifier, api_key)
        self.is_reasoning = llm.is_reasoning
        self.capabilities = ModelCapabilities.from_llm(llm)
        # These models can be given a tool in the middle of a turn, but not on Vertex.
        self.takes_tool_releases = not on_vertex and llm.identifier.startswith(
            TOOL_RELEASE_MODELS
        )
        # One service runs every round of a turn; later rounds (tool results,
        # a paused turn) continue in the container that already holds the files.
        self._sandbox_container_id: Optional[str] = None
        # Calls of Claude's own tools that run at the start of the next round.
        self._waiting_server_calls: List[Dict] = []
        # The files and the turn they were put on. Later rounds put them there
        # again, because Claude's thinking is bound to everything before it.
        self._sandbox_uploads: Optional[Tuple[List[str], int]] = None

    @property
    def client(self) -> AsyncAnthropic:
        """
        Lazy initialization of Claude client.

        This prevents issues with async HTTP clients in RQ background workers
        by creating the client on first use rather than during __init__.
        """
        if self._client is None:
            self._client = provider_clients.async_claude_client(self.api_key)
        return self._client

    async def close(self) -> None:
        """Release the client in the event loop that owns this service."""
        if self._client is None:
            return
        client, self._client = self._client, None
        try:
            await client.close()
        except Exception:
            logger.exception("Failed to close document provider client")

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
        Stream chat completions from Claude API.

        This is the main public method for streaming responses. It orchestrates
        the entire streaming process with clear separation of concerns.

        Args:
            messages: List of message dictionaries with 'role' and 'content'
            max_tokens: Maximum number of tokens to generate
            temperature: Controls randomness (0.0 to 1.0)
            images: List of image dicts for vision support
            tools: Optional tools for web search support

        Yields:
            LLMStreamEvent
        """
        try:
            # Step 1: Prepare messages with vision if needed
            prepared_messages = self.attach_images(messages, images)

            # Step 2: Create streaming response
            sandbox = self._open_sandbox_marker(prepared_messages, tools)
            new_container = self._sandbox_container_id is None
            stream = await self._create_stream(
                prepared_messages,
                max_tokens,
                temperature,
                effort,
                tools,
                allow_tool_calls,
            )

            # Step 3: Process and yield stream events
            resolved_effort = self.capabilities.resolve_effort(effort)
            async for event in ClaudeStreamProcessor.process_stream(
                stream, self._waiting_server_calls
            ):
                if event.usage is not None:
                    usage = dict(event.usage)
                    if usage.get("stop_reason"):
                        self._waiting_server_calls = usage.get(
                            "waiting_server_calls", []
                        )
                    usage["request_max_tokens"] = max_tokens
                    if resolved_effort:
                        usage["effort"] = resolved_effort
                    container_id = usage.pop("sandbox_container_id", None)
                    if sandbox and container_id:
                        self._sandbox_container_id = container_id
                    if sandbox and usage.get("stop_reason"):
                        await self._collect_sandbox_outputs(
                            usage, sandbox, new_container
                        )
                    yield LLMStreamEvent.usage_frame(usage)
                else:
                    yield event

        except Exception as e:
            logger.exception(f"Error streaming chat completion: {str(e)}")
            error_message = ClaudeErrorHandler.format_error(e)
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

        This method handles both regular completions and structured outputs.

        Args:
            messages: List of message dictionaries
            max_tokens: Maximum number of tokens to generate
            temperature: Controls randomness (0.0 to 1.0)
            structured_spec: Optional schema specification for structured outputs

        Returns:
            Complete generated response text
        """
        if structured_spec:
            return await self._get_structured_completion(
                messages, max_tokens, temperature, effort, structured_spec
            )

        # Default: use streaming and aggregate
        stream = self.stream_chat_completion(messages, max_tokens, temperature, effort)
        return await StreamAggregator.aggregate_stream(stream)

    async def generate_structured_output(
        self,
        messages: List[Dict[str, str]],
        response_schema: Dict,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        effort: Optional[str] = None,
    ) -> Dict:
        """Generate a response matching a JSON schema via Claude's structured outputs."""
        result, _ = await self.generate_structured_output_with_usage(
            messages, response_schema, max_tokens, temperature, effort
        )
        return result

    async def generate_structured_output_with_usage(
        self,
        messages: List[Dict[str, str]],
        response_schema: Dict,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        effort: Optional[str] = None,
    ) -> Tuple[Dict, Dict[str, int]]:
        """Structured output plus normalized token usage for service billing.

        Structured outputs need a Claude 4.x or newer model; a Claude 3 model
        is swapped for Sonnet 4.5 for this call only.
        """
        logger.info(
            f"[Claude] generate_structured_output with schema: {list(response_schema.get('properties', {}).keys())}"
        )

        model_to_use = self.model
        if "claude-3" in self.model:
            model_to_use = provider_clients.claude_model(
                "claude-sonnet-4-5-20250929", self.api_key
            )
            logger.info(
                f"[Claude] Model {self.model} doesn't support structured output, using {model_to_use}"
            )

        # Extract system message (Claude requires it separately)
        system_message, filtered_messages = MessageFormatter.extract_system_messages(
            messages
        )

        params = {
            "model": model_to_use,
            "max_tokens": max_tokens,
            "messages": ClaudeVisionHandler.convert_image_parts(filtered_messages),
        }
        self._apply_claude_sampling(params, temperature, effort)
        params.setdefault("output_config", {})["format"] = {
            "type": "json_schema",
            "schema": response_schema,
        }
        self._move_untyped_fields_to_extra_body(params)

        if system_message:
            params["system"] = system_message

        try:
            response = await self.client.messages.create(**params)

            # Check for refusal
            if response.stop_reason == "refusal":
                raise ValueError("Claude refused to generate structured output")

            # Thinking models put a thinking block before the JSON text block.
            text = next(
                (block.text for block in response.content if block.type == "text"),
                None,
            )
            if not text:
                raise ValueError("Empty response from Claude structured output")

            usage = getattr(response, "usage", None)
            return json.loads(text), {
                "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
            }

        except Exception as e:
            logger.exception(f"[Claude] generate_structured_output error: {str(e)}")
            raise ValueError(f"Structured output generation failed: {str(e)}")

    # ==================== Private Methods ====================

    def attach_images(
        self, messages: List[Dict], images: Optional[List[Dict]]
    ) -> List[Dict]:
        """
        Prepare messages by adding vision content if needed.

        Args:
            messages: Original messages
            images: Optional images to add

        Returns:
            Messages with vision content added
        """
        if not images:
            return messages

        return ClaudeVisionHandler.add_images_to_messages(messages, images)

    async def _create_stream(
        self,
        messages: List[Dict],
        max_tokens: int,
        temperature: float,
        effort: Optional[str],
        tools: Optional[List[Dict]],
        allow_tool_calls: bool = True,
    ):
        """
        Create Claude streaming response.

        Args:
            messages: Prepared messages
            max_tokens: Max tokens to generate
            temperature: Temperature setting
            tools: Optional tools configuration

        Returns:
            Claude message stream
        """
        marker = sandbox_marker(tools)
        sandbox = self._open_sandbox_marker(messages, tools)
        call_params = self._build_stream_params(
            messages,
            max_tokens,
            temperature,
            effort,
            [tool for tool in tools or [] if tool is not marker],
        )
        if marker:
            call_params["tools"] = [
                *call_params.get("tools", []),
                ANTHROPIC_CODE_EXECUTION_TOOL,
            ]
        if sandbox:
            await self._open_sandbox(call_params, sandbox)
            self._move_untyped_fields_to_extra_body(call_params)
        if call_params.get("tools") and not allow_tool_calls:
            # Claude binds its earlier thinking to the tool list, so a round
            # that must answer in text keeps the tools and forbids calling them.
            call_params["tool_choice"] = {"type": "none"}

        return await self.client.messages.create(**call_params)

    @staticmethod
    def _open_sandbox_marker(
        messages: List[Dict], tools: Optional[List[Dict]]
    ) -> Optional[Dict]:
        """DARE's sandbox marker, on from the start or released since."""
        return sandbox_marker(tools) or sandbox_marker(
            list(released_tools(messages).values())
        )

    async def _open_sandbox(self, params: Dict, sandbox: Dict) -> None:
        """Give code execution its container, holding the files."""
        if self._sandbox_container_id:
            params["container"] = self._sandbox_container_id
        else:
            file_ids = await AnthropicSandboxFiles(
                self.client, self.api_key
            ).provider_file_ids(sandbox["dare_file_ids"], sandbox["dare_owner_ids"])
            turn = newest_user_turn(params["messages"])
            if file_ids and turn is not None:
                self._sandbox_uploads = (file_ids, turn)
        if self._sandbox_uploads:
            attach_container_uploads(params["messages"], *self._sandbox_uploads)

    async def _collect_sandbox_outputs(
        self, usage: Dict, sandbox: Dict, new_container: bool
    ) -> None:
        """Download the files the model saved and price its container."""
        file_ids = usage.pop("sandbox_output_file_ids", None) or []
        if file_ids:
            usage["sandbox_files"] = await AnthropicSandboxFiles(
                self.client, self.api_key
            ).download(file_ids)
        ran_code = any(
            call.get("name") == SANDBOX_TOOL_NAME
            for call in usage.get("provider_tool_calls") or []
        )
        if new_container and (sandbox["dare_file_ids"] or ran_code):
            usage["sandbox_fee"] = float(ANTHROPIC_CONTAINER_FEE)

    def _build_stream_params(
        self,
        messages: List[Dict],
        max_tokens: int,
        temperature: float,
        effort: Optional[str],
        tools: Optional[List[Dict]],
    ) -> Dict:
        """
        Build parameters for Claude stream API call.

        Args:
            messages: List of messages
            max_tokens: Max tokens to generate
            temperature: Temperature setting
            tools: Optional tools configuration

        Returns:
            API call parameters dictionary
        """
        # Convert internal (OpenAI-format) messages: extracts the system
        # prompt and translates tool_calls / role:"tool" turns into Claude's
        # tool_use / tool_result content blocks.
        system_message, converted_messages = ClaudeMessageConverter.convert(messages)

        params = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": converted_messages,
            "stream": True,
        }
        self._apply_claude_sampling(params, temperature, effort)
        self._move_untyped_fields_to_extra_body(params)

        # Add system message if present
        if system_message:
            params["system"] = [
                {
                    "type": "text",
                    "text": system_message,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        self._mark_what_comes_again(converted_messages)

        # Add tools if provided (convert from OpenAI format to Claude format)
        if tools:
            claude_tools = self._convert_tools_to_claude_format(tools)
            params["tools"] = claude_tools
            betas = []
            released = list(released_tools(messages).values())
            if ClaudeWebFetchTools.has_web_fetch([*claude_tools, *released]):
                betas.append(ClaudeWebFetchTools.BETA_HEADER)
            if released:
                betas.append(TOOL_RELEASE_BETA)
            if betas:
                params["extra_headers"] = {"anthropic-beta": ",".join(betas)}
            logger.debug(
                f"[Claude] Converted {len(tools)} tools to Claude format: {[t.get('name') for t in claude_tools]}"
            )
            # Let LLM decide when to use tools (auto is default, so no need to set explicitly)

        return params

    @staticmethod
    def _mark_what_comes_again(messages: List[Dict]) -> None:
        """Let Claude keep the prompt up to the latest turn, and up to the last answer.

        The next request then pays the full price only for what is new. Mostly it begins
        with this whole prompt, but what goes with one question alone, such as a picked
        skill, stands after the last answer and is gone by then.
        """
        # A tool release is a system message, which takes no breakpoint here.
        turns = [turn for turn in messages if turn["role"] != "system"]
        answers = [turn for turn in turns if turn["role"] == "assistant"]
        for turn in (*answers[-1:], *turns[-1:]):
            content = turn.get("content")
            if isinstance(content, str) and content:
                content = [{"type": "text", "text": content}]
            if content and content[-1].get("type") in CACHEABLE_BLOCKS:
                *others, last = content
                marked = {**last, "cache_control": {"type": "ephemeral"}}
                turn["content"] = [*others, marked]

    def _apply_claude_sampling(
        self,
        params: Dict,
        temperature: float,
        effort: Optional[str] = None,
    ) -> None:
        """Apply generation controls in the Anthropic dialect.

        ``output_config`` and ``thinking`` are Anthropic shapes, so they are
        written here rather than by a shared helper — every other transport
        rejects them as unknown arguments.
        """
        if self.capabilities.supports_temperature:
            params["temperature"] = temperature

        resolved_effort = self.capabilities.resolve_effort(effort)
        if resolved_effort:
            params["output_config"] = {"effort": resolved_effort}

        if (
            self.capabilities.supports_adaptive_thinking
            and self.capabilities.default_adaptive_thinking_enabled
        ):
            params["thinking"] = {"type": "adaptive", "display": "summarized"}

    @staticmethod
    def _move_untyped_fields_to_extra_body(params: Dict) -> None:
        """
        Send newer Anthropic fields before the installed SDK exposes typed args.

        The local anthropic SDK accepts ``thinking`` directly, but not
        ``output_config`` or ``container`` yet. Passing them through
        ``extra_body`` preserves the wire payload without tripping client-side
        argument validation.
        """
        for field in ("output_config", "container"):
            value = params.pop(field, None)
            if value:
                params.setdefault("extra_body", {})[field] = value

    def _convert_tools_to_claude_format(self, tools: List[Dict]) -> List[Dict]:
        """
        Convert OpenAI-style tool definitions to Claude format.

        OpenAI format:
        {
            "type": "function",
            "function": {
                "name": "...",
                "description": "...",
                "parameters": {...}
            }
        }

        Claude format:
        {
            "name": "...",
            "description": "...",
            "input_schema": {...}
        }

        Args:
            tools: List of tools in OpenAI format

        Returns:
            List of tools in Claude format
        """
        claude_tools = []
        for tool in tools:
            # Check if it's already in Claude format
            if "name" in tool and "input_schema" in tool:
                claude_tools.append(tool)
                continue

            # Convert from OpenAI format
            if tool.get("type") == "function" and "function" in tool:
                func = tool["function"]
                claude_tool = {
                    "name": func.get("name", ""),
                    "description": func.get("description", ""),
                    "input_schema": func.get(
                        "parameters", {"type": "object", "properties": {}}
                    ),
                }
                claude_tools.append(claude_tool)
            elif "type" in tool and "name" in tool:
                claude_tools.append(tool)
            else:
                # Unknown format, try to pass through
                logger.warning(f"Unknown tool format, passing through: {tool}")
                claude_tools.append(tool)

        return claude_tools

    async def _get_structured_completion(
        self,
        messages: List[Dict],
        max_tokens: int,
        temperature: float,
        effort: Optional[str],
        structured_spec: Dict,
    ) -> str:
        """
        Get structured output using Claude's native structured output API.

        Transforms the unified spec to Claude's output_config.format and
        returns JSON.

        Args:
            messages: List of messages
            max_tokens: Max tokens to generate
            temperature: Temperature setting
            structured_spec: Unified schema specification

        Returns:
            JSON string response from the model
        """
        # Transform unified spec to Claude's JSON schema format
        response_schema = SchemaTransformer.transform_for_claude(structured_spec)

        if not response_schema:
            logger.warning(
                "[Claude] Could not transform spec to schema, falling back to streaming"
            )
            stream = self.stream_chat_completion(
                messages, max_tokens, temperature, effort
            )
            return await StreamAggregator.aggregate_stream(stream)

        # Use native structured output API
        logger.info(
            f"[Claude] Using native structured output with schema: {list(response_schema.get('properties', {}).keys())}"
        )
        result = await self.generate_structured_output(
            messages=messages,
            response_schema=response_schema,
            max_tokens=max_tokens,
            temperature=temperature,
            effort=effort,
        )

        # Return as JSON string (consistent with other providers)
        return json.dumps(result)

    # ==================== Static Methods ====================

    @staticmethod
    def get_web_search_tool() -> Dict:
        """
        Get the native web search tool definition for Claude API.

        Returns:
            Web search tool dictionary
        """
        return ClaudeWebSearchTools.get_tool_definition()

    @staticmethod
    def get_web_fetch_tool() -> Dict:
        """
        Get the native web fetch tool definition for Claude API.

        Returns:
            Web fetch tool dictionary
        """
        return ClaudeWebFetchTools.get_tool_definition()
