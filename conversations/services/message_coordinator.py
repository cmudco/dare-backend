"""
Message Coordinator Service

Orchestrates the complete message lifecycle for WebSocket conversations:
- Message creation and validation
- AI response streaming with billing
- Image generation
- Learning progress assessment
- Message finalization

This coordinator encapsulates the core business logic that was previously
duplicated across ChatConsumer and PublicBotConsumer.
"""

import asyncio
import json
import logging
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional

from channels.db import database_sync_to_async
from django.db.models import Exists, OuterRef
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from redis.exceptions import RedisError

from assessments.services.lock import gate_turn
from billing.constants import LITELLM_SPEND_LIMIT_REACHED
from billing.exceptions import BotModelUnavailable, PaymentRequiredError
from common.casing import camelize_payload
from conversations.api.serializers import ArtifactListSerializer
from conversations.constants import (
    ANSWER_ERROR_CODES,
    DEFAULT_AI_SENDER_NAME,
    DEFAULT_CONVERSATION_TITLE,
    SEARCH_TOOL_RESULTS,
    ArtifactStatus,
    ErrorCode,
    ErrorMessage,
    SenderType,
    ToolCallOrigin,
    ToolCallStatus,
)
from conversations.models import (
    LLM,
    Artifact,
    Conversation,
    Message,
    MessageToolCall,
    Snippet,
    WebSearchSource,
)
from conversations.services import generation_registry
from conversations.services.ensemble_service import (
    EnsembleTurnService,
    ensemble_enabled_for,
)
from conversations.services.image_generation_service import ImageGenerationService
from conversations.services.interaction_policy import (
    ChatToolPolicy,
    can_ask,
    hold_manual_tools,
    settle_open_calls,
)
from conversations.services.message_helpers import (  # Database helpers; Learning progress helpers; Billing helpers; Finalization helpers; Regeneration helpers
    build_generated_image_data,
    build_transcription_data,
    fetch_preceding_user_message,
    fetch_reply_to,
    finalize_message,
    get_ai_message_by_id,
    get_conversation_default_descriptor,
    handle_insufficient_balance,
    parse_model_id,
    prepare_regeneration_data,
    run_learning_progress_stream,
    should_generate_title,
)
from conversations.services.message_validation_service import MessageValidationService
from conversations.services.next_step import (
    next_action,
    shown_while_streaming,
    take_next_step,
)
from conversations.services.reply_news import (
    announce_failed_reply,
    announce_finished_reply,
    approval_settled,
)
from conversations.services.source_groups import SOURCE_KEYS, add_group_files
from conversations.services.tool_loop_binding import ChatToolLoopBinding
from conversations.services.tool_loop_service import ToolLoopResult, ToolLoopService
from conversations.services.tool_result_search import offers_result_search
from conversations.services.turn_files import (
    BotFilesUnavailable,
    hold_to_readable_files,
)
from conversations.services.web_search_source_service import WebSearchSourceService
from conversations.services.websocket_response_service import WebSocketResponseService
from core.services.api_key_service import (
    ProviderKeyMissing,
    get_chat_dispatch_credentials,
)
from core.services.billing_service import BillingService
from core.services.code_sandbox import sandbox_outputs, save_sandbox_file
from core.services.conversation_service import ConversationService
from core.services.dtos import LLMDescriptor, LLMQueryRequestBuilder
from core.services.file_upload_service import FileUploadService
from core.services.learning_progress_service import LearningProgressService
from core.services.llm_service import LLMService
from core.services.sb_client import SocraticBooksClient
from core.services.tool_loop.events import ToolEventEmitter
from core.services.tool_loop.policy import RunFreely, ToolLoopPolicy
from dare_tools.services.retrieval_tool_executor import RetrievalScope
from feature_flags.constants import ENABLE_RAG
from feature_flags.services import is_flag_enabled_for_user
from memory.tasks import run_memory_writer
from notifications.services import announce
from users.constants import AuthSourceChoice
from users.utils import should_run_learning_progress

logger = logging.getLogger(__name__)

BOT_OWNER_ALLOWANCE_USED = _(
    "This bot's owner has used their AI gateway allowance. Ask them to raise it."
)

# Socket error code for each billing refusal a turn can hit before dispatch.
_DISPATCH_ERROR_CODES = {
    LITELLM_SPEND_LIMIT_REACHED: ErrorCode.SPEND_LIMIT_REACHED,
    "BOT_CAP_REACHED": "bot_cap_reached",
    "BOT_CONFIG_UNAVAILABLE": "bot_config_unavailable",
    "LITELLM_UNAVAILABLE": ErrorCode.VALIDATION_ERROR,
}


# Regenerating an older reply is rare; a reconnect checks only the recent ones.
RECENT_REPLIES_CHECKED = 20
ONLY_A_NEXT_STEP = _("The next step is below.")
INTERRUPTED_REPLY = (
    "*This answer was interrupted before it finished. "
    "Your request is saved, so you can regenerate it.*"
)


class MessageCoordinator:
    """Coordinates message handling logic for WebSocket consumers."""

    def __init__(
        self,
        conversation: Conversation,
        user=None,  # Can be None for public bots
        platform: str = "DARE",
        send_callback: Optional[Callable] = None,
    ):
        """
        Initialize the message coordinator.

        Args:
            conversation: The conversation instance
            user: User object (None for public bots)
            platform: Platform name ("DARE" or "SocraticBots")
            send_callback: Async callback for sending WebSocket messages
        """
        self.conversation = conversation
        self.user = user
        self.platform = platform
        self.send_callback = send_callback

        # Initialize services
        self.conversation_service = ConversationService()
        self.llm_service = LLMService()
        self.billing_service = BillingService()
        self.learning_progress_service = LearningProgressService()
        self.tool_loop_service = ToolLoopService(self.llm_service)

        # Track active artifact generation tasks for cancellation
        self._artifact_tasks: Dict[str, asyncio.Task] = {}
        # In-flight AI turns keyed by message id, plus the subset currently
        # inside the tool loop (the only phase that knows how to unwind).
        self._generation_tasks: Dict[int, asyncio.Task] = {}
        self._cancellable_message_ids: set = set()
        self._recheck_task: Optional[asyncio.Task] = None

    async def send(self, data: Dict[str, Any]):
        """Send data through WebSocket if callback is available."""
        if self.send_callback:
            try:
                await self.send_callback(json.dumps(camelize_payload(data)))
            except ConnectionError:
                logger.debug("Client disconnected while sending WebSocket message")
            except Exception:
                logger.exception("Failed to send WebSocket message")

    async def send_error(
        self, error_code: str, error_message: str, details: Optional[Dict] = None
    ):
        """Send error response through WebSocket."""
        await self._record_error(error_code, error_message)
        error_payload = WebSocketResponseService.format_error(
            error_code, error_message, details
        )
        await self.send(error_payload)

    async def _record_error(self, error_code: str, error_message: str) -> None:
        """Keep why the latest attempt failed: the alert is gone once dismissed."""
        await self._save_last_error(
            {
                "code": error_code,
                "message": error_message,
                "at": timezone.now().isoformat(),
            }
        )
        if error_code in ANSWER_ERROR_CODES:
            await database_sync_to_async(announce)(
                announce_failed_reply, self.conversation.pk
            )

    @database_sync_to_async
    def _save_last_error(self, last_error: Optional[Dict[str, str]]) -> None:
        # A queryset update: concurrent tasks hold other copies of this row.
        Conversation._base_manager.filter(pk=self.conversation.pk).update(
            last_error=last_error
        )

    async def _save_attached_images(self, images: List[Dict]) -> List[int]:
        """
        Save base64 images as File objects and return their IDs.

        Args:
            images: List of base64 image dicts from frontend

        Returns:
            List of saved File IDs
        """
        if not images:
            return []

        saved_files = await database_sync_to_async(
            FileUploadService.save_base64_images
        )(images=images, user=self.user, is_public=(self.user is None))
        file_ids = [f.id for f in saved_files]
        if file_ids:
            logger.info(f"Saved {len(file_ids)} attached images for message")
        return file_ids

    async def _handle_generated_image(
        self, usage: Dict, message_data: Dict, message_obj: "Message"
    ) -> Optional[Dict]:
        """
        Handle a generated image: save file and build response data.

        Args:
            usage: Usage dict containing image_bytes and metadata
            message_data: Original message data with prompt
            message_obj: Message to attach the image to

        Returns:
            Dict with image data for frontend, or None if no image
        """
        if not usage.get("image_bytes"):
            return None

        generated_file = await database_sync_to_async(
            ImageGenerationService.save_generated_image
        )(
            image_bytes=usage["image_bytes"],
            prompt=message_data["message"],
            metadata=ImageGenerationService.extract_image_metadata(usage),
            user=self.user,
            is_public=(self.user is None),
        )

        if not generated_file:
            return None

        await database_sync_to_async(message_obj.files.add)(generated_file)

        # Build and return the image data dict using helper function
        return build_generated_image_data(
            generated_file, message_data["message"], usage
        )

    async def _save_web_search_sources(
        self, message_obj: "Message", token_usage: Optional[Dict], regenerate: bool
    ) -> None:
        """
        Save web search sources if present in token usage.

        Args:
            message_obj: Message to attach sources to
            token_usage: Usage dict possibly containing web_search_sources
            regenerate: Whether this is a regeneration (clears old sources first)
        """
        if not token_usage or not token_usage.get("web_search_sources"):
            return

        if regenerate:
            await WebSearchSourceService.delete_sources_for_message(message_obj)

        await WebSearchSourceService.save_sources(
            message=message_obj,
            sources=token_usage["web_search_sources"],
        )

    async def _save_provider_tool_calls(
        self, message_obj: "Message", token_usage: Optional[Dict], regenerate: bool
    ) -> None:
        """
        Save provider-native server tool calls, such as Anthropic web fetch or
        Gemini URL Context.

        These are not executed by DARE or MCP; the provider executes them and
        returns the result in the same model response. Persisting them in
        MessageToolCall keeps the frontend display consistent with existing
        DARE/MCP tool call history.
        """
        if not token_usage or not token_usage.get("provider_tool_calls"):
            return

        @database_sync_to_async
        def save_tool_calls():
            if regenerate:
                MessageToolCall.objects.filter(
                    message=message_obj,
                    origin=ToolCallOrigin.PROVIDER,
                ).delete()

            for tool_call in token_usage["provider_tool_calls"]:
                arguments = tool_call.get("arguments") or "{}"
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {"raw": arguments}

                status = tool_call.get("status") or ToolCallStatus.COMPLETED
                result = tool_call.get("result")
                error = None
                if isinstance(result, dict) and result.get("error_code"):
                    error = result["error_code"]
                    status = ToolCallStatus.FAILED

                MessageToolCall.objects.create(
                    message=message_obj,
                    tool_call_id=tool_call.get("id", ""),
                    server_slug=tool_call.get("provider", "anthropic"),
                    origin=ToolCallOrigin.PROVIDER,
                    tool_name=tool_call.get("name", "provider_tool"),
                    arguments=arguments,
                    status=status,
                    result=json.dumps(result or {}),
                    error=error,
                    executed_at=timezone.now(),
                )

        await save_tool_calls()

    async def _save_sandbox_files(
        self, message_obj: "Message", token_usage: Optional[Dict], regenerate: bool
    ) -> None:
        """Attach the charts and files the code sandbox produced to the reply.

        A regenerated reply drops the previous attempt's outputs even when the
        new attempt produced none.
        """
        sandbox_files = (token_usage or {}).get("sandbox_files") or []
        if not sandbox_files and not regenerate:
            return

        @database_sync_to_async
        def attach():
            if regenerate:
                message_obj.files.remove(*sandbox_outputs(message_obj))
            for sandbox_file in sandbox_files:
                message_obj.files.add(save_sandbox_file(sandbox_file, self.user))

        await attach()

    async def _save_memory_context(
        self,
        message_obj: "Message",
        token_usage: Optional[Dict],
    ) -> None:
        """
        Save memory context items to the message if present in token usage.

        Args:
            message_obj: Message to save memory context on
            token_usage: Usage dict possibly containing memory_context
        """
        if not token_usage or not token_usage.get("memory_context"):
            return

        message_obj.memory_context_data = token_usage["memory_context"]
        await database_sync_to_async(message_obj.save)(
            update_fields=["memory_context_data"]
        )

    async def _enqueue_memory_writer(self, message_obj: "Message") -> None:
        """Queue memory processing after a completed reply."""
        try:
            await database_sync_to_async(run_memory_writer.delay)(message_obj.id)
        except Exception:
            # A queue failure must not discard an already delivered reply.
            logger.exception(
                "[MessageCoordinator] failed to enqueue memory writer for mid=%s",
                message_obj.id,
            )

    async def _mark_as_regenerated(self, message: "Message") -> None:
        """Mark a message as regenerated if applicable."""
        message.is_regenerated = True
        await database_sync_to_async(message.save)(update_fields=["is_regenerated"])

    async def handle_new_message(
        self,
        message_data: Dict[str, Any],
        sender_name: str = None,
        model_id: Optional[str] = None,
    ) -> Optional[Message]:
        """
        Handle creation of a new user message and generate AI response.

        Args:
            message_data: Validated message data dictionary
            sender_name: Name of the sender (user email or "Anonymous User")
            model_id: Optional opaque dispatch id override (string). The FE
                hands back the same id the picker endpoint emitted; the BE
                inverts the encoding in ``parse_model_id``.

        Returns:
            The AI message object if successful, None otherwise
        """
        try:
            if await self._refused_by_assessment(message_data):
                return None

            # A panel or council answers through its chairman: that is the
            # model the message is attributed to and pre-checked against.
            ensemble = await self._ensemble_for_turn(message_data)
            descriptor = await self._get_descriptor(
                ensemble.chairman_id
                if ensemble
                else (model_id or message_data.get("model_id"))
            )
            if descriptor is None:
                await self._send_model_unavailable()
                return None
            dispatch_handle = descriptor.to_dispatch_handle()

            if await self._refused_by_billing(descriptor):
                return None

            # Save attached images and combine with existing file_ids
            attached_image_ids = await self._save_attached_images(
                message_data.get("images", [])
            )
            all_file_ids = list(
                set((message_data.get("file_ids") or []) + attached_image_ids)
            )

            # Create user message
            user_message = await self.conversation_service.create_message(
                conversation=self.conversation,
                sender_type=SenderType.PLAYER,
                message_content=message_data["message"],
                sender=sender_name,
                file_ids=all_file_ids,
                tag_ids=message_data.get("tag_ids"),
                embedding_ids=message_data.get("embedding_ids"),
                descriptor=descriptor,
            )

            # Send user message to client
            user_message_payload = await WebSocketResponseService.format_message(
                message=user_message, is_sender=True
            )
            await self.send(user_message_payload)

            ai_message = await self._start_reply(descriptor)

            # Generate conversation title if first message (User + AI = 2 messages)
            if await should_generate_title(self.conversation):
                asyncio.create_task(self._generate_conversation_title())

            # Stream AI response
            await self._run_generation(
                message_data=message_data,
                message_obj=ai_message,
                llm=dispatch_handle,
                regenerate=False,
            )

            return ai_message

        except Exception as e:
            logger.exception(f"Error handling new message: {str(e)}")
            await self.send_error(
                ErrorCode.PROCESSING_ERROR, ErrorMessage.PROCESSING_ERROR
            )
            return None

    async def handle_regenerate_response(
        self,
        message_data: Dict[str, Any],
        model_id: Optional[str] = None,
    ) -> Optional[Message]:
        """
        Handle regeneration of an existing AI message.

        Args:
            message_data: Validated message data dictionary (must include message_id)
            model_id: Optional opaque dispatch id override (see
                ``handle_new_message`` for the encoding).

        Returns:
            The regenerated AI message object if successful, None otherwise
        """
        try:
            if await self._refused_by_assessment(message_data):
                return None

            # Get message_id from message_data
            message_id = message_data.get("message_id")
            if not message_id:
                await self.send_error(
                    ErrorCode.MISSING_DATA, ErrorMessage.MISSING_MESSAGE_ID
                )
                return None

            # Get the existing AI message to regenerate
            ai_message = await get_ai_message_by_id(message_id, self.conversation.id)

            if not ai_message:
                await self.send_error(
                    ErrorCode.INVALID_MESSAGE, ErrorMessage.INVALID_MESSAGE
                )
                return None

            # Get the preceding user message
            preceding_user_message = await self._get_preceding_user_message(
                before=ai_message
            )
            if not preceding_user_message:
                await self.send_error(
                    ErrorCode.NO_USER_MESSAGE, ErrorMessage.NO_USER_MESSAGE
                )
                return None

            return await self._answer_again(
                message_data=message_data,
                user_message=preceding_user_message,
                reply=ai_message,
                model_id=model_id,
            )

        except Exception as e:
            logger.exception(f"Error regenerating response: {str(e)}")
            await self.send_error(
                ErrorCode.REGENERATE_ERROR, ErrorMessage.REGENERATE_ERROR
            )
            return None

    async def handle_edit_message(
        self, message_data: Dict[str, Any]
    ) -> Optional[Message]:
        """
        Replace the latest user message's text and answer the new version.

        Only the latest one: later turns were written in reply to the old text.

        Args:
            message_data: Validated message data dictionary, with the new text
                in ``message`` and the user message's id in ``message_id``

        Returns:
            The AI message that answers the edit, None when it was refused
        """
        try:
            if await self._refused_by_assessment(message_data):
                return None

            new_text = message_data["message"]
            if not new_text:
                await self.send_error(
                    ErrorCode.MISSING_DATA, ErrorMessage.MISSING_MESSAGE_CONTENT
                )
                return None

            user_message = await self._get_preceding_user_message()
            if user_message is None or str(user_message.id) != str(
                message_data["message_id"]
            ):
                await self.send_error(ErrorCode.INVALID_EDIT, ErrorMessage.INVALID_EDIT)
                return None

            return await self._answer_again(
                message_data=message_data,
                user_message=user_message,
                reply=await fetch_reply_to(user_message),
                new_text=new_text,
            )

        except Exception as e:
            logger.exception(f"Error editing message: {str(e)}")
            await self.send_error(ErrorCode.EDIT_ERROR, ErrorMessage.EDIT_ERROR)
            return None

    async def _answer_again(
        self,
        message_data: Dict[str, Any],
        user_message: Message,
        reply: Optional[Message],
        model_id: Optional[str] = None,
        new_text: Optional[str] = None,
    ) -> Optional[Message]:
        """Answer ``user_message`` again, over ``reply`` when it still has one.

        ``new_text`` replaces the user message's text. It is saved only once
        nothing can refuse the turn, so a refused edit changes nothing.
        """
        # Two turns on one reply would take each other's calls and text. It can be
        # open for long: a call may wait half an hour for the user.
        if reply and await generation_registry.live_ids(
            self.conversation.id, [reply.id]
        ):
            await self.send_error(ErrorCode.REPLY_RUNNING, ErrorMessage.REPLY_RUNNING)
            return None

        # Without an explicit override the reply's recorded model answers. For
        # LITELLM messages the previous dispatch is reconstructed from
        # `litellm_key` + `litellm_model_name`.
        ensemble = await self._ensemble_for_turn(message_data)
        descriptor = await self._get_descriptor(
            (
                ensemble.chairman_id
                if ensemble
                else (model_id or message_data.get("model_id"))
            ),
            default=LLMDescriptor.from_message(reply),
        )
        if descriptor is None:
            await self._send_model_unavailable()
            return None

        # Handle special model regeneration (image generator, audio transcriber)
        dispatch_handle, turn_data = await prepare_regeneration_data(
            ai_message=reply,
            llm=descriptor.to_dispatch_handle(),
            message_data=message_data,
            preceding_user_message=user_message,
            send_error_callback=self.send_error,
        )
        if dispatch_handle is None:
            return None  # Error already sent

        if await self._refused_by_billing(descriptor):
            return None

        if new_text is not None:
            turn_data["message"] = new_text
            await self.conversation_service.edit_message(user_message, new_text)
            await self.send(
                await WebSocketResponseService.format_message(
                    message=user_message, message_type="edit_message", is_sender=True
                )
            )

        regenerate = reply is not None
        if regenerate:
            await self._clear_regeneration_run_state(reply, descriptor)
            await self._send_regeneration_placeholder(reply)
        else:
            reply = await self._start_reply(descriptor)

        await self._run_generation(
            message_data=turn_data,
            message_obj=reply,
            llm=dispatch_handle,
            regenerate=regenerate,
        )
        return reply

    async def _start_reply(self, descriptor: LLMDescriptor) -> Message:
        """Create the empty AI message a turn streams into and show it."""
        ai_message = await self.conversation_service.create_message(
            conversation=self.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message_content="",
            sender=DEFAULT_AI_SENDER_NAME,
            descriptor=descriptor,
        )
        # Live from the moment it exists, so an empty reply with no live
        # key always means its turn died.
        await generation_registry.mark_live(ai_message.id, self.conversation.id)
        await self.send(
            await WebSocketResponseService.format_message(
                message=ai_message, is_sender=False, streaming=True
            )
        )
        return ai_message

    async def _send_regeneration_placeholder(self, ai_message: Message) -> None:
        """Send streaming placeholder to show loading animation on frontend."""
        ai_message.message = ""
        placeholder_payload = await WebSocketResponseService.format_message(
            message=ai_message,
            message_type="message",
            is_sender=False,
            streaming=True,
            regenerate=True,
        )
        await self.send(placeholder_payload)

    @database_sync_to_async
    def _clear_regeneration_run_state(
        self, ai_message: Message, descriptor: LLMDescriptor
    ) -> None:
        """Remove prior-run state before regenerating an assistant message.

        The reply is billed and labelled by its recorded model, so it takes
        the one that is about to answer.

        Artifacts are detached, not deleted: they remain available in the
        conversation artifact library while the regenerated message gets a
        clean set of cards and model-visible artifact associations.
        """
        Snippet.active_objects.filter(message=ai_message).delete()
        WebSearchSource.active_objects.filter(message=ai_message).delete()
        MessageToolCall.objects.filter(message=ai_message).delete()
        Artifact.active_objects.filter(message=ai_message).update(message=None)
        # Capture the pre-regeneration text NOW: the placeholder sender blanks
        # ai_message.message in memory right after this, so waiting until
        # finalization (the old behavior) captured an empty string.
        if not ai_message.original_message and ai_message.message:
            ai_message.original_message = ai_message.message
        ai_message.retrieval_trace = None
        ai_message.context_trace = None
        ai_message.memory_context_data = []
        ai_message.usage_details = None
        ai_message.deliberation = None
        ai_message.next_action = None
        ai_message.workflow_run = None
        ai_message.llm_name = None
        for field, value in descriptor.message_fields.items():
            setattr(ai_message, field, value)
        ai_message.save(
            update_fields=[
                *descriptor.message_fields,
                "llm_name",
                "original_message",
                "retrieval_trace",
                "context_trace",
                "memory_context_data",
                "usage_details",
                "deliberation",
                "next_action",
                "workflow_run",
            ]
        )

    async def _run_generation(self, message_obj: Message, **kwargs) -> None:
        """Run ``stream_ai_response`` as an owned task so it can be cancelled."""
        await self._save_last_error(None)
        task = asyncio.create_task(
            self.stream_ai_response(message_obj=message_obj, **kwargs)
        )
        self._generation_tasks[message_obj.id] = task
        heartbeat = asyncio.create_task(self._keep_turn_live(message_obj.id, task))
        try:
            await task
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            logger.info("[journey] mid=%s generation task cancelled", message_obj.id)
        finally:
            heartbeat.cancel()
            self._generation_tasks.pop(message_obj.id, None)
            try:
                await generation_registry.clear(message_obj.id)
            except RedisError:
                logger.exception("Could not clear generation %s", message_obj.id)

    async def _keep_turn_live(self, message_id: int, task: asyncio.Task) -> None:
        """Publish the turn as running and act on Stop sent to any worker.

        A reconnecting browser can land on another worker or socket, so the
        registry, not this coordinator, is how it finds and stops the turn.
        """
        conversation_id = str(self.conversation.id)
        while not task.done():
            try:
                await generation_registry.mark_live(message_id, conversation_id)
                if await generation_registry.stop_requested(
                    message_id
                ) and self.cancel_generation(message_id):
                    logger.info("[journey] mid=%s stop requested", message_id)
            except RedisError:
                logger.exception("Generation heartbeat failed for %s", message_id)
            await asyncio.sleep(generation_registry.HEARTBEAT_SECONDS)

    async def _record_history_limit(self, history_limit: int) -> None:
        """Keep the conversation's stored window equal to what the bot replays."""
        if self.conversation.history_limit == history_limit:
            return
        # A queryset update, not save(): the first turn's title task refreshes
        # this same instance concurrently and would reset the field before save.
        await database_sync_to_async(
            Conversation.active_objects.filter(pk=self.conversation.pk)
            .exclude(history_limit=history_limit)
            .update
        )(history_limit=history_limit)
        self.conversation.history_limit = history_limit

    async def _ensemble_for_turn(self, message_data: Dict[str, Any]):
        """The turn's ensemble request, or None when the feature is off for this user.

        The picker cannot send one without the flag, so a payload that
        arrives anyway is dropped in place: the turn runs single-model.
        """
        ensemble = message_data.get("ensemble")
        if ensemble is None:
            return None
        if not await database_sync_to_async(ensemble_enabled_for)(self.user):
            message_data["ensemble"] = None
            return None
        return ensemble

    async def _refused_by_assessment(self, message_data: Dict[str, Any]) -> bool:
        """Hold the turn to the user's running assessment; True when it may not run.

        A turn that runs inside an assessment has ``message_data`` cut down in
        place to what the assessment allows.
        """
        refusal = await database_sync_to_async(gate_turn)(
            self.user, self.conversation, message_data
        )
        if refusal is None:
            return False
        await self.send_error(refusal.value, str(refusal.label))
        return True

    async def _drop_disabled_sources(self, message_data: Dict[str, Any]) -> None:
        """Empty the turn's document sources when they are switched off.

        The picker is hidden with the flag, but a conversation saved earlier
        still replays its selection, so the turn runs without sources rather
        than failing.
        """
        if not any(message_data.get(key) for key in SOURCE_KEYS):
            return
        if await database_sync_to_async(is_flag_enabled_for_user)(
            self.user, ENABLE_RAG
        ):
            return
        for key in SOURCE_KEYS:
            message_data[key] = []

    def cancel_generation(self, message_id: int) -> bool:
        """Cancel the in-flight AI turn; returns True when a cancel was issued."""
        task = self._generation_tasks.get(message_id)
        if (
            task is None
            or task.done()
            or message_id not in self._cancellable_message_ids
        ):
            return False
        self._cancellable_message_ids.discard(message_id)
        task.cancel()
        return True

    async def request_stop(self, message_id: Optional[int]) -> bool:
        """Stop a running reply here or on another worker; None means the newest."""
        if message_id is None:
            replies = await self._recent_ai_replies()
            live = await generation_registry.live_ids(
                self.conversation.id, [reply.id for reply in replies]
            )
            if not live:
                return False
            message_id = max(live)
        return await generation_registry.request_stop(self.conversation.id, message_id)

    async def sync_generations(self) -> None:
        """Tell a (re)subscribing client how each recent reply stands.

        Persisted history holds only the empty placeholder until a turn is
        finalized. A turn still running on any worker is announced as
        ``generation_active``; one that died with its worker is saved as
        interrupted so it stops looking like an empty answer.
        """
        live = await self._settle_dead_generations()
        for message_id in live:
            await self.send({"type": "generation_active", "messageId": message_id})
        if live:
            self._recheck_task = asyncio.create_task(self._recheck_generations())

    async def _recheck_generations(self) -> None:
        """A worker killed moments before still looks live until its key expires."""
        await asyncio.sleep(generation_registry.LIVE_TTL_SECONDS)
        await self._settle_dead_generations()

    async def _settle_dead_generations(self) -> List[int]:
        """Close what replies without a running turn left open; returns the live
        ones."""
        replies = await self._recent_ai_replies()
        live = await generation_registry.live_ids(
            self.conversation.id, [reply.id for reply in replies]
        )
        ended = [reply for reply in replies if reply.id not in live]
        await self._settle_open_calls([reply.id for reply in ended])
        for reply in ended:
            if generation_registry.is_interrupted(reply.message, reply.has_files):
                await self._mark_interrupted(reply)
        return sorted(live)

    @database_sync_to_async
    def _recent_ai_replies(self) -> List[Message]:
        return list(
            Message.active_objects.filter(
                conversation=self.conversation,
                sender_type=SenderType.AI_ASSISTANT,
            )
            .annotate(
                has_files=Exists(
                    Message.files.through.objects.filter(message_id=OuterRef("pk"))
                )
            )
            .order_by("-id")[:RECENT_REPLIES_CHECKED]
        )

    async def _settle_open_calls(self, message_ids: List[int]) -> None:
        for call in await database_sync_to_async(settle_open_calls)(message_ids):
            await ToolEventEmitter(
                self.send, {"message_id": call.message_id}
            ).tool_call_result(
                call.tool_call_id,
                call.tool_name,
                call.server_slug,
                call.origin,
                call.round_index,
                status=call.status,
                error=call.error,
            )
        if self.user:
            await database_sync_to_async(announce)(
                approval_settled, self.user.id, message_ids
            )

    async def _mark_interrupted(self, reply: Message) -> None:
        updated = await database_sync_to_async(
            Message._base_manager.filter(pk=reply.pk, message="").update
        )(message=INTERRUPTED_REPLY)
        if not updated:
            return
        reply.message = INTERRUPTED_REPLY
        await self._record_error(ErrorCode.STREAM_ERROR, ErrorMessage.INTERRUPTED)
        logger.info("[journey] mid=%s marked interrupted", reply.id)
        await self.send(
            await WebSocketResponseService.format_message(
                message=reply, is_sender=False, streaming=False
            )
        )

    async def stream_ai_response(
        self,
        message_data: Dict[str, Any],
        message_obj: Message,
        llm: LLM,
        regenerate: bool = False,
    ):
        """
        Stream AI response with billing checks.

        Standard chat runs through the bounded tool loop (ToolLoopService):
        the model streams, executes tools, sees their results as native
        tool turns, and keeps going until it answers in text or the round
        cap forces a final answer. Image generation and audio transcription
        remain single-pass flows.

        Args:
            message_data: Validated message data
            message_obj: Empty AI message object to populate
            llm: LLM instance to use
            regenerate: Whether this is a regeneration request
        """
        try:
            held_tools = ()
            if can_ask(self.user, self.platform):
                held_tools = await database_sync_to_async(hold_manual_tools)(
                    self.conversation, message_data
                )
            logger.info(
                "[journey] mid=%s turn start: conv=%s regenerate=%s rag=%s "
                "dare_tools=%s mcp_servers=%s artifacts=%s web_search=%s",
                message_obj.id,
                self.conversation.id,
                regenerate,
                message_data.get("rag_mode"),
                message_data.get("dare_tool_slugs") or [],
                message_data.get("mcp_server_ids") or [],
                message_data.get("artifacts_enabled", False),
                message_data.get("web_search_enabled", False),
            )
            await self._drop_disabled_sources(message_data)
            if self.user is not None:
                await database_sync_to_async(add_group_files)(self.user, message_data)
            await database_sync_to_async(hold_to_readable_files)(
                message_data, self.conversation
            )
            # Build LLM query request using DTO builder
            # Note: mcp_server_ids are automatically extracted in the builder
            request = LLMQueryRequestBuilder.from_message_data(
                message=message_data["message"],
                conversation=self.conversation,
                user=self.user,
                message_data=message_data,
                llm=llm,
                message_obj=message_obj,
                platform=self.platform,
                held_tools=held_tools,
            )
            if self.platform == AuthSourceChoice.SOCRATIC_BOTS:
                await self._record_history_limit(request.context.history_limit)
            if await database_sync_to_async(offers_result_search)(
                self.conversation, request
            ):
                request = replace(
                    request,
                    dare_tool_slugs=(*request.dare_tool_slugs, SEARCH_TOOL_RESULTS),
                )

            # Image generation / audio transcription bypass the tool loop —
            # single-pass flows with their own usage payloads.
            if (
                request.requires_audio_transcription()
                or request.requires_image_generation()
            ):
                await self._stream_media_response(
                    request, message_data, message_obj, llm, regenerate
                )
                return

            retrieval_scope = RetrievalScope(
                embedding_ids=tuple(request.context.embedding_ids or ()),
                tag_ids=tuple(request.context.tag_ids or ()),
                folder_ids=tuple(request.context.folder_ids or ()),
                library_ids=tuple(request.context.library_ids or ()),
                graph_ids=tuple(request.context.graph_ids),
                user_id=self.user.id if self.user else None,
                payer_bot_id=self.conversation.bot_id if self.user is None else None,
                file_owner_id=request.context.file_owner_id,
                max_context_snippets=request.context.max_context_snippets,
                similarity_threshold=request.context.document_similarity_threshold,
            )

            binding = ChatToolLoopBinding(
                message_obj=message_obj,
                conversation=self.conversation,
                user=self.user,
                llm=llm,
                send_callback=self.send,
                billing_service=self.billing_service,
                policy=self._tool_policy(message_obj),
                regenerate=regenerate,
            )
            ensemble = message_data.get("ensemble")
            self._cancellable_message_ids.add(message_obj.id)
            try:
                if ensemble:
                    # Panel/council: the workflow engine fans the turn out to
                    # the bench and the chairman streams the answer. Comes
                    # back in the tool loop's shape so finalization is shared.
                    result = await EnsembleTurnService(
                        send=self.send, resolve_descriptor=self._get_descriptor
                    ).run(
                        ensemble=ensemble,
                        message_data=message_data,
                        message_obj=message_obj,
                        conversation=self.conversation,
                        user=self.user,
                        platform=self.platform,
                        regenerate=regenerate,
                    )
                else:
                    result = await self.tool_loop_service.run(
                        request=request,
                        binding=binding,
                        retrieval_scope=retrieval_scope,
                        regenerate=regenerate,
                    )
            finally:
                self._cancellable_message_ids.discard(message_obj.id)
                await self._settle_open_calls([message_obj.id])

            if result.cancelled or result.timed_out or result.interrupted:
                result.text, next_step = shown_while_streaming(result.text), None
            else:
                result.text, next_step = take_next_step(result.text)
            if next_step and not result.text:
                result.text = str(ONLY_A_NEXT_STEP)

            if result.cancelled:
                # The loop swallowed the CancelledError; clear the task's
                # pending-cancel state so finalization awaits run normally.
                asyncio.current_task().uncancel()
                await self._finalize_cancelled_turn(message_obj, result, regenerate)
                return

            if result.interrupted:
                await self._finalize_interrupted_turn(message_obj, result)
                return

            token_usage = result.token_usage
            if result.timed_out:
                # A stalled provider stream ends the turn, but everything
                # that already happened is real: keep the streamed text,
                # bill the accumulated usage, and be honest about the cut.
                await self._finalize_timed_out_turn(message_obj, result, regenerate)
                return

            # Persist provider observability even when no visible text was
            # emitted. Hidden thinking can consume the entire token budget.
            await self._save_usage_breakdown(message_obj, result.usage_breakdown)

            if result.text.strip():
                await self._save_web_search_sources(
                    message_obj, token_usage, regenerate
                )
                await self._save_provider_tool_calls(
                    message_obj, token_usage, regenerate
                )
                await self._save_sandbox_files(message_obj, token_usage, regenerate)
                await self._save_memory_context(message_obj, token_usage)
                logger.info(
                    "[journey] mid=%s finalizing: text=%d chars, tokens=%s/%s",
                    message_obj.id,
                    len(result.text),
                    (token_usage or {}).get("input_tokens"),
                    (token_usage or {}).get("output_tokens"),
                )
                # Saved first: the client asks why as soon as the reply arrives.
                if result.provider_failure:
                    await self._record_error(
                        ErrorCode.AI_RESPONSE_ERROR, result.provider_failure
                    )
                if next_step:
                    message_obj.next_action = next_action(
                        next_step, result.rounds_capped
                    )
                await self._finalize_message(
                    message_obj=message_obj,
                    ai_response=result.text,
                    token_usage=token_usage,
                    regenerate=regenerate,
                )

                if not result.provider_failure:
                    await database_sync_to_async(announce)(
                        announce_finished_reply, message_obj
                    )

                # Write only new, memory-enabled turns from authenticated users.
                if (
                    not regenerate
                    and self.user is not None
                    and request.context.use_memory
                ):
                    await self._enqueue_memory_writer(message_obj)

                # Run learning progress assessment (Socratic only, sequential after AI response)
                if not regenerate and should_run_learning_progress(
                    self.platform, message_data.get("enable_progress")
                ):
                    await self._run_learning_progress_stream(
                        message_data, message_obj, llm
                    )
            elif result.tool_calls_made:
                # Edge case: tools ran but the model produced no text.
                logger.error(
                    "[MessageCoordinator] Tools ran but no response was generated; "
                    "finalizing with fallback message.",
                    extra={
                        "stream_failure": "empty_response",
                        "message_id": message_obj.id,
                    },
                )
                await self._record_error(
                    ErrorCode.AI_RESPONSE_ERROR, ErrorMessage.EMPTY_RESPONSE
                )
                await self._finalize_message(
                    message_obj=message_obj,
                    ai_response=(
                        "The tool execution completed but I was unable to "
                        "generate a response. Please try again."
                    ),
                    token_usage=token_usage,
                    regenerate=regenerate,
                )
            else:
                # Some provider streams can close cleanly without yielding a
                # token or an exception. Treat that as a completed failure,
                # otherwise the original empty placeholder remains forever.
                logger.error(
                    "[MessageCoordinator] Provider stream ended without text "
                    "or tool calls; finalizing with retry guidance.",
                    extra={
                        "stream_failure": "empty_response",
                        "message_id": message_obj.id,
                    },
                )
                await self._record_error(
                    ErrorCode.AI_RESPONSE_ERROR, ErrorMessage.EMPTY_RESPONSE
                )
                await self._finalize_message(
                    message_obj=message_obj,
                    ai_response=(
                        "I couldn’t generate a response for that request. "
                        "Your request is saved—please retry it."
                    ),
                    token_usage=token_usage,
                    regenerate=regenerate,
                )

        except BotFilesUnavailable as error:
            logger.error("Message %s not answered: %s", message_obj.id, error)
            await self._finalize_message(
                message_obj=message_obj,
                ai_response=ErrorMessage.BOT_FILES_UNAVAILABLE,
                token_usage=None,
                regenerate=regenerate,
            )
            await self.send_error(
                ErrorCode.STREAM_ERROR, ErrorMessage.BOT_FILES_UNAVAILABLE
            )

        except Exception as e:
            logger.exception(f"Error streaming AI response: {str(e)}")
            # Never leave the placeholder as an empty, apparently streaming
            # message. Persist a visible recovery state so refresh and socket
            # reconnects agree about how the turn ended.
            await self._finalize_message(
                message_obj=message_obj,
                ai_response=(
                    "I couldn’t complete that response because the model stopped "
                    "responding. Your request is saved—please retry it."
                ),
                token_usage=None,
                regenerate=regenerate,
            )
            await self.send_error(ErrorCode.STREAM_ERROR, ErrorMessage.STREAM_ERROR)

    def _tool_policy(self, message_obj: Message) -> ToolLoopPolicy:
        if can_ask(self.user, self.platform):
            return ChatToolPolicy(message_obj, self.conversation, self.user)
        return RunFreely()

    async def _stream_media_response(
        self,
        request,
        message_data: Dict[str, Any],
        message_obj: Message,
        llm: LLM,
        regenerate: bool,
    ):
        """Single-pass streaming for image generation / audio transcription."""
        try:
            bot_message_id = message_obj.id
            ai_response_accumulator = ""
            token_usage = None
            generated_image_data = None
            generated_transcription_data = None

            async for chunk, usage in self.llm_service.query(request):
                if usage:
                    token_usage = usage

                    # Handle generated image
                    if usage.get("image_bytes"):
                        generated_image_data = await self._handle_generated_image(
                            usage, message_data, message_obj
                        )

                    # Handle audio transcription (final result)
                    if usage.get("transcription_result"):
                        generated_transcription_data = build_transcription_data(usage)

                    # Check billing during streaming (only for authenticated users)
                    if self.user:
                        can_continue, error_response = (
                            await self.billing_service.check_streaming_credit_usage(
                                self.user, llm, token_usage
                            )
                        )
                        if not can_continue:
                            await self._handle_insufficient_balance(
                                message_obj,
                                ai_response_accumulator,
                                token_usage,
                                error_response,
                            )
                            return

                # Send chunk to client
                # Keep whitespace-only chunks: providers (e.g. Responses API)
                # stream newlines as standalone deltas; dropping them destroys
                # markdown structure.
                if chunk:
                    ai_response_accumulator += chunk
                    payload = WebSocketResponseService.format_streaming_chunk(
                        message_id=bot_message_id,
                        chunk=ai_response_accumulator,
                        is_complete=False,
                        metadata={
                            "senderName": DEFAULT_AI_SENDER_NAME,
                            "senderType": SenderType.AI_ASSISTANT,
                            "streaming": True,
                            "regenerate": regenerate,
                            "createdAt": message_obj.created_at.isoformat(),
                        },
                    )
                    await self.send(payload)

            # Ensure we always finalize the message
            if ai_response_accumulator.strip():
                # Save memory context if present (before finalization)
                await self._save_memory_context(message_obj, token_usage)

                await self._finalize_message(
                    message_obj=message_obj,
                    ai_response=ai_response_accumulator,
                    token_usage=token_usage,
                    regenerate=regenerate,
                    generated_image_data=generated_image_data,
                    generated_transcription_data=generated_transcription_data,
                )
                await database_sync_to_async(announce)(
                    announce_finished_reply, message_obj
                )

        except Exception as e:
            logger.exception(f"Error streaming media response: {str(e)}")
            await self.send_error(ErrorCode.STREAM_ERROR, ErrorMessage.STREAM_ERROR)

    async def _finalize_timed_out_turn(
        self, message_obj: Message, result: ToolLoopResult, regenerate: bool
    ) -> None:
        """Finalize a turn whose provider stream went idle mid-way.

        The partial text stays (the user already read it), the accumulated
        usage is billed, and completed tool work keeps its persisted rows —
        so the notice must not tell the user to retry when tools already
        produced artifacts.
        """
        token_usage = result.token_usage
        await self._save_usage_breakdown(message_obj, result.usage_breakdown)
        if result.text.strip():
            notice = "The model stopped responding, so this answer was cut short."
            if result.tool_calls_made:
                notice += " The work completed by tools so far has been kept."
            ai_response = f"{result.text}\n\n*{notice}*"
            await self._save_web_search_sources(message_obj, token_usage, regenerate)
            await self._save_provider_tool_calls(message_obj, token_usage, regenerate)
            await self._save_memory_context(message_obj, token_usage)
        elif result.tool_calls_made:
            ai_response = (
                "The model stopped responding before it could summarize, but "
                "the tool work it completed has been kept. You can ask me to "
                "continue from here."
            )
        else:
            ai_response = (
                "I couldn’t complete that response because the model stopped "
                "responding. Your request is saved—please retry it."
            )
        await self._finalize_message(
            message_obj=message_obj,
            ai_response=ai_response,
            token_usage=token_usage,
            regenerate=regenerate,
        )
        await self.send_error(ErrorCode.STREAM_ERROR, ErrorMessage.MODEL_STALLED)

    async def _finalize_cancelled_turn(
        self, message_obj: Message, result: ToolLoopResult, regenerate: bool
    ) -> None:
        """Finalize a turn the user stopped: keep what streamed, bill what was observed."""
        token_usage = result.token_usage
        await self._save_usage_breakdown(message_obj, result.usage_breakdown)
        if result.text.strip():
            ai_response = f"{result.text}\n\n*Generation stopped.*"
            await self._save_web_search_sources(message_obj, token_usage, regenerate)
            await self._save_provider_tool_calls(message_obj, token_usage, regenerate)
            await self._save_memory_context(message_obj, token_usage)
        else:
            ai_response = "*Generation stopped before a response was produced.*"
        await self._finalize_message(
            message_obj=message_obj,
            ai_response=ai_response,
            token_usage=token_usage,
            regenerate=regenerate,
        )

    async def _finalize_interrupted_turn(
        self, message_obj: Message, result: ToolLoopResult
    ) -> None:
        """Persist provider observability before an insufficient-credit exit."""
        await self._save_usage_breakdown(message_obj, result.usage_breakdown)
        await self._handle_insufficient_balance(
            message_obj,
            result.text,
            result.token_usage or {},
            result.error_response,
        )

    @database_sync_to_async
    def _save_usage_breakdown(
        self, message_obj: Message, usage_breakdown: List[Dict]
    ) -> None:
        """Persist token observability for every provider round."""
        if not usage_breakdown:
            return
        try:
            message_obj.usage_details = usage_breakdown
            updated = Message._base_manager.filter(pk=message_obj.pk).update(
                usage_details=usage_breakdown
            )
            # Clients soft-delete, so a vanished row is an anomaly worth a Sentry event.
            if not updated:
                logger.error(
                    "Message %s row vanished mid-stream; usage breakdown dropped.",
                    message_obj.id,
                )
        except Exception:
            logger.exception(
                "Failed to save usage breakdown",
                extra={"message_id": message_obj.id},
            )

    async def _finalize_message(
        self,
        message_obj: Message,
        ai_response: str,
        token_usage: Optional[Dict],
        regenerate: bool = False,
        generated_image_data: Optional[Dict] = None,
        generated_transcription_data: Optional[Dict] = None,
    ):
        """Finalize AI message with billing or budget update."""
        return await finalize_message(
            message_obj=message_obj,
            ai_response=ai_response,
            token_usage=token_usage,
            regenerate=regenerate,
            generated_image_data=generated_image_data,
            generated_transcription_data=generated_transcription_data,
            user=self.user,
            conversation=self.conversation,
            billing_service=self.billing_service,
            send_callback=self.send,
            send_error_callback=self.send_error,
            mark_as_regenerated_callback=self._mark_as_regenerated,
        )

    async def _refused_by_billing(self, descriptor: LLMDescriptor) -> bool:
        """Report why this turn can't be paid for or dispatched; True when it may not run."""
        if self.user:
            # LiteLLM-routed dispatches never debit the DARE wallet: their
            # zero-rate handle makes this check pass.
            if not await self.billing_service.check_sufficient_credits(
                self.user, descriptor.to_dispatch_handle()
            ):
                await self.send_error(
                    ErrorCode.INSUFFICIENT_CREDITS, ErrorMessage.INSUFFICIENT_CREDITS
                )
                return True
        elif self.conversation.bot_id:
            cap_error = await database_sync_to_async(self._public_bot_cap_error)(
                self.conversation.bot_id
            )
            if cap_error:
                await self.send_error(cap_error["code"], cap_error["message"])
                return True
        return await self._reject_if_undispatchable(descriptor)

    async def _reject_if_undispatchable(self, descriptor: LLMDescriptor) -> bool:
        """Resolve this turn's credentials up front and report why they can't be.

        The same resolution runs again at dispatch; doing it here keeps a spend
        limit or an unsponsorable bot model from creating an empty reply.
        """
        try:
            await get_chat_dispatch_credentials(
                descriptor.provider,
                self.user,
                bot_id=self.conversation.bot_id,
                litellm_model_ref=descriptor.litellm_model_ref,
            )
        except BotModelUnavailable as error:
            await self.send_error(ErrorCode.BOT_MODEL_UNAVAILABLE, str(error))
            return True
        except ProviderKeyMissing:
            await self.send_error(
                ErrorCode.PROVIDER_NOT_CONFIGURED, ErrorMessage.PROVIDER_NOT_CONFIGURED
            )
            return True
        except PaymentRequiredError as error:
            message = str(error)
            if (
                self.conversation.bot_id is not None
                and error.code == LITELLM_SPEND_LIMIT_REACHED
            ):
                # In a bot the gateway allowance spent is the owner's, not the chatter's.
                message = str(BOT_OWNER_ALLOWANCE_USED)
            await self.send_error(
                _DISPATCH_ERROR_CODES.get(error.code, ErrorCode.INSUFFICIENT_BALANCE),
                message,
                error.details,
            )
            return True
        return False

    async def _send_model_unavailable(self) -> None:
        if self.conversation.bot_id is not None:
            await self.send_error(
                ErrorCode.BOT_MODEL_UNAVAILABLE, str(BotModelUnavailable())
            )
            return
        await self.send_error(ErrorCode.VALIDATION_ERROR, "Selected AI model not found")

    @staticmethod
    def _public_bot_cap_error(bot_id: int) -> Optional[Dict[str, Any]]:
        config = SocraticBooksClient.get_bot_billing_config(bot_id)
        if config is None:
            return {
                "code": "bot_config_unavailable",
                "message": "Unable to verify this public bot's deployment budget.",
            }
        if not config.is_active or not config.is_publicly_deployed:
            return {
                "code": "bot_unavailable",
                "message": "This bot is not currently available for public use.",
            }
        if config.budget is None or config.budget <= 0:
            return {
                "code": "bot_cap_reached",
                "message": "This bot is missing a public deployment budget cap.",
            }
        if config.budget_used >= config.budget:
            return {
                "code": "bot_cap_reached",
                "message": "This bot has reached its public deployment budget cap.",
            }
        return None

    async def _handle_insufficient_balance(
        self,
        message_obj: Message,
        ai_response: str,
        token_usage: Dict,
        error_response: Dict,
    ):
        """Handle mid-stream insufficient balance."""
        return await handle_insufficient_balance(
            message_obj=message_obj,
            ai_response=ai_response,
            token_usage=token_usage,
            error_response=error_response,
            billing_service=self.billing_service,
            send_callback=self.send,
            send_error_callback=self.send_error,
        )

    async def _fetch_progress_llm(self, llm_id) -> Optional[LLM]:
        """Resolve the Socratic progress-assessment LLM by numeric id.

        Progress LLMs are configured per-bot in Socratic Bots and are always
        DB-backed (never LiteLLM-routed), so we stringify the bare id to
        feed the opaque-id parser.
        """
        if llm_id is None:
            return None
        descriptor = await self._get_descriptor(str(llm_id))
        return descriptor.llm if descriptor and not descriptor.is_synthetic else None

    async def _run_learning_progress_stream(
        self,
        message_data: Dict[str, Any],
        message_obj: Message,
        llm: LLM,
    ):
        """Stream learning progress assessment (Socratic only)."""
        return await run_learning_progress_stream(
            conversation=self.conversation,
            message_data=message_data,
            message_obj=message_obj,
            llm=llm,
            platform=self.platform,
            learning_progress_service=self.learning_progress_service,
            billing_service=self.billing_service,
            user=self.user,
            send_callback=self.send,
            get_llm_callback=self._fetch_progress_llm,
        )

    async def _generate_conversation_title(self):
        """Generate conversation title asynchronously (fire and forget)."""
        try:
            # Refresh conversation from DB
            await database_sync_to_async(self.conversation.refresh_from_db)()

            # Skip if title already set
            if self.conversation.title not in (None, "", DEFAULT_CONVERSATION_TITLE):
                return

            # Get latest user message for title generation
            user_message = await self._get_preceding_user_message()
            if not user_message:
                return

            # The background-model service owns model, wallet, and billing.
            title = await self.conversation_service.generate_title(
                user_message.message,
                user=self.user,
                public_bot_id=(self.conversation.bot_id if self.user is None else None),
            )

            # Update conversation
            await self.conversation_service.update_conversation_title(
                self.conversation, title
            )

            # Send title to client
            payload = {"type": "conversation_title", "title": title}
            await self.send(payload)

        except Exception as e:
            logger.exception(f"Error generating conversation title: {str(e)}")
            # Non-fatal error

    async def _get_descriptor(
        self,
        model_id: Optional[str],
        default: Optional[LLMDescriptor] = None,
    ) -> Optional[LLMDescriptor]:
        """Resolve an opaque ``model_id`` from the FE to a runtime descriptor.

        Args:
            model_id: Opaque identifier from the FE — either ``"<int>"`` (a
                DB-backed LLM PK) or ``"litellm:<key_pk>:<model>"``. Decoded
                in ``parse_model_id``.
            default: Descriptor to return when ``model_id`` is empty.

        Returns:
            ``LLMDescriptor`` for the chosen model, or ``None`` when neither
            the id nor the conversation default resolves.
        """
        if model_id:
            return await parse_model_id(
                model_id, user=self.user, bot_id=self.conversation.bot_id
            )
        if default is not None:
            return default
        return await get_conversation_default_descriptor(
            self.conversation, user=self.user
        )

    async def _get_preceding_user_message(
        self, before: Optional[Message] = None
    ) -> Optional[Message]:
        return await fetch_preceding_user_message(self.conversation, before)

    async def send_conversation_history(self):
        """Send conversation history and artifacts to client."""
        try:
            # Use the existing fetch_chat_history_from_db method
            # which returns already formatted and camelized history
            history = await self.conversation_service.fetch_chat_history_from_db(
                self.conversation
            )

            # Fetch all artifacts for this conversation
            artifacts = await self._fetch_conversation_artifacts()

            # Send as conversation_history message with artifacts
            payload = {
                "type": "conversation_history",
                "conversationHistory": history,
                "artifacts": artifacts,  # Include artifacts for preloading
            }
            await self.send(payload)

        except Exception as e:
            logger.exception(f"Error sending conversation history: {str(e)}")

    async def _fetch_conversation_artifacts(self):
        """Fetch all artifacts for the current conversation."""

        def _get_artifacts():

            artifacts = (
                Artifact.active_objects.filter(conversation=self.conversation)
                .select_related("conversation", "artifact_group", "parent_artifact")
                .order_by("-created_at")
            )
            serializer = ArtifactListSerializer(artifacts, many=True)
            return serializer.data

        artifacts_data = await database_sync_to_async(_get_artifacts)()
        # Camelize the artifact data to match frontend expectations
        return camelize_payload(artifacts_data)

    async def send_latest_learning_progress(self):
        """Send latest learning progress assessment to client (Socratic only)."""
        try:
            latest = await self.learning_progress_service.get_latest_assessment(
                self.conversation
            )
            payload = {
                "type": "latest_progress",
                "conversationId": self.conversation.conversation_id,
                "assessment": latest,  # None or dict
            }
            await self.send(payload)

        except Exception as e:
            logger.exception(f"Error sending latest progress: {str(e)}")
            # Non-fatal; send None assessment
            payload = {
                "type": "latest_progress",
                "conversationId": self.conversation.conversation_id,
                "assessment": None,
            }
            await self.send(payload)
