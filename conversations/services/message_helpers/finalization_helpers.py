"""
Finalization Helpers Module

Functions for finalizing AI messages after streaming completes.
Extracted from MessageCoordinator to improve modularity.

These functions handle:
- Saving original message content for regenerations
- Billing finalization
- Sending final message payload to client
"""

import logging
from typing import Awaitable, Callable, Dict, Optional

from channels.db import database_sync_to_async
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError

from billing.exceptions import PaymentRequiredError
from conversations.constants import ErrorCode, ErrorMessage
from conversations.models import Conversation, Message
from conversations.services.websocket_response_service import WebSocketResponseService
from core.services.sb_client import SocraticBooksClient

logger = logging.getLogger(__name__)

UNSAVED_REPLY = (
    "*This answer could not be saved. "
    "Your request is saved, so you can regenerate it.*"
)


@database_sync_to_async
def _conversation_was_deleted(conversation_id) -> bool:
    """True when the conversation row no longer exists."""
    return not Conversation._base_manager.filter(pk=conversation_id).exists()


@database_sync_to_async
def _refresh_deletion_flags(message_obj: Message) -> bool:
    """Reload delete flags so finalize's full save() keeps a mid-stream delete.

    Returns False when the row was hard-deleted.
    """
    try:
        message_obj.refresh_from_db(fields=["is_active", "is_deleted"])
    except Message.DoesNotExist:
        return False
    return True


async def finalize_message(
    message_obj: Message,
    ai_response: str,
    token_usage: Optional[Dict],
    regenerate: bool,
    generated_image_data: Optional[Dict],
    generated_transcription_data: Optional[Dict],
    user,
    conversation,
    billing_service,
    send_callback: Callable[[Dict], Awaitable[None]],
    send_error_callback: Callable[[str, str, Optional[Dict]], Awaitable[None]],
    mark_as_regenerated_callback: Callable[[Message], Awaitable[None]],
) -> bool:
    """
    Finalize AI message with billing.

    For both authenticated users and anonymous public-bot users,
    ``billing_service.finalize_ai_message`` is invoked. The bot router resolves
    the chatter's wallet when authenticated, or the bot owner's wallet for
    anonymous public-bot traffic.

    Args:
        message_obj: Message object to finalize
        ai_response: Complete AI response text
        token_usage: Token usage dictionary
        regenerate: Whether this is a regeneration
        generated_image_data: Optional image generation data
        generated_transcription_data: Optional audio transcription data
        user: User instance (None for anonymous public-bot calls). Currently
            unused — preserved for call-site compatibility.
        conversation: Conversation instance (currently unused, kept for
            call-site compatibility)
        billing_service: BillingService instance
        send_callback: Async callback for sending WebSocket messages
        send_error_callback: Async callback for sending error messages
        mark_as_regenerated_callback: Async callback for marking message as regenerated

    Returns:
        Whether the reply is saved and can be read.
    """

    async def fail(code: str, reason: str, details: Optional[Dict] = None) -> bool:
        # Left empty, it would look like a reply that a restart cut off.
        await database_sync_to_async(
            Message._base_manager.filter(pk=message_obj.pk, message="").update
        )(message=UNSAVED_REPLY)
        await send_error_callback(code, reason, details)
        return False

    try:
        # Deleting a conversation takes its messages with it. If that happened
        # while this answer was still streaming there is nothing left to
        # finalize, and going ahead is actively harmful: `save()` falls back to
        # INSERT when its UPDATE matches no rows, so it would recreate the
        # message against a conversation that no longer exists and fail on the
        # foreign key. Nobody is waiting for the payload either — the client
        # closed the chat.
        if await _conversation_was_deleted(message_obj.conversation_id):
            logger.info(
                "Conversation %s was deleted mid-stream; discarding message %s.",
                message_obj.conversation_id,
                message_obj.id,
            )
            return False

        if not await _refresh_deletion_flags(message_obj):
            logger.error(
                "Message %s row vanished mid-stream; finalize skipped.", message_obj.id
            )
            return False

        # Save original message content on first regeneration
        if regenerate and not message_obj.original_message:
            message_obj.original_message = message_obj.message
            await database_sync_to_async(message_obj.save)(
                update_fields=["original_message"]
            )

        finalized_message = await database_sync_to_async(
            billing_service.finalize_ai_message
        )(message_obj, ai_response, token_usage or {})

        cost = getattr(finalized_message, "cost", None) or 0
        if (
            conversation
            and conversation.bot_id
            and getattr(conversation, "user_id", None) is None
            and cost > 0
        ):
            await database_sync_to_async(SocraticBooksClient.update_bot_budget)(
                conversation.bot_id,
                cost,
            )

        if regenerate:
            await mark_as_regenerated_callback(finalized_message)

        # The user deleted this answer mid-stream: it is billed, but re-sending
        # it would put it back on their screen.
        if message_obj.is_deleted:
            logger.info(
                "Message %s was deleted mid-stream; billed, not sent.", message_obj.id
            )
            return False

        # Send final message to client
        final_payload = await WebSocketResponseService.format_message(
            message=finalized_message,
            message_type="message",
            is_sender=False,
            streaming=False,
            regenerate=regenerate,
            generated_image=generated_image_data,
            generated_transcription=generated_transcription_data,
        )

        await send_callback(final_payload)
        logger.info(
            "[journey] mid=%s final message sent: cost=%s", message_obj.id, cost
        )
        return True

    except DjangoValidationError as e:
        logger.error(f"Validation error finalizing message: {str(e)}")
        return await fail(ErrorCode.VALIDATION_ERROR, str(e))
    except PaymentRequiredError as e:
        logger.error("Payment required finalizing message: %s", str(e))
        return await fail(e.code, str(e), e.details)
    except IntegrityError:
        # Same deletion, lost to the race between the check above and the
        # write. Expected, not a fault: log it as such rather than paging
        # someone. Any other integrity failure is a real bug and still reports.
        if await _conversation_was_deleted(message_obj.conversation_id):
            logger.info(
                "Conversation %s was deleted mid-finalize; discarding message %s.",
                message_obj.conversation_id,
                message_obj.id,
            )
            return False
        logger.exception("Integrity error finalizing message")
        return await fail(ErrorCode.FINALIZE_ERROR, ErrorMessage.FINALIZE_ERROR)
    except Exception as e:
        logger.exception(f"Error finalizing message: {str(e)}")
        return await fail(ErrorCode.FINALIZE_ERROR, ErrorMessage.FINALIZE_ERROR)
