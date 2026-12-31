"""
Regeneration Helpers Module

Functions for preparing message regeneration data.
Extracted from MessageCoordinator to improve modularity.

These functions handle:
- Preparing regeneration data based on original message type
- Switching models for image generation regeneration
- Handling audio transcription regeneration
"""

import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from conversations.constants import ErrorCode
from conversations.models import LLM, Message
from conversations.services.message_helpers.db_helpers import (
    get_message_document_files,
    get_message_image_file_ids,
    get_message_media_file_ids,
)
from conversations.services.source_groups import SOURCE_KEYS

logger = logging.getLogger(__name__)


async def prepare_regeneration_data(
    ai_message: Optional[Message],
    llm: LLM,
    message_data: Dict[str, Any],
    preceding_user_message: Message,
    send_error_callback: Callable[[str, str, Optional[Dict]], Awaitable[None]],
) -> Tuple[Optional[LLM], Dict[str, Any]]:
    """
    Prepare message data for regeneration based on original message type.

    Handles special cases:
    - Image generation: Re-run image generation with same prompt
    - Audio transcription: Re-run transcription with original media files
    - Regular chat: Disable special modes

    Args:
        ai_message: The AI message being regenerated, None if it was deleted
        llm: The LLM to use (may be overridden)
        message_data: Original message data dictionary
        preceding_user_message: The user message that preceded the AI response
        send_error_callback: Async callback for sending error messages

    Returns:
        Tuple of (llm, regeneration_message_data) or (None, {}) on error
    """
    original_llm = ai_message.llm if ai_message else None
    regeneration_message_data = message_data.copy()
    regeneration_message_data["message"] = preceding_user_message.message

    # Image generator: re-run with the same prompt and the images it edited
    if llm and llm.is_image_generator:
        regeneration_message_data["image_generation_enabled"] = True
        image_ids = await get_message_image_file_ids(preceding_user_message)
        regeneration_message_data["media_ids"] = list(
            dict.fromkeys((message_data.get("media_ids") or []) + image_ids)
        )

    elif original_llm and original_llm.is_audio_transcriber and llm == original_llm:
        media_file_ids = message_data.get(
            "media_ids"
        ) or await get_message_media_file_ids(preceding_user_message)

        if not media_file_ids:
            await send_error_callback(
                ErrorCode.VALIDATION_ERROR,
                "Cannot regenerate transcription: No audio/video files found.",
                None,
            )
            return None, {}

        regeneration_message_data["audio_transcription_enabled"] = True
        regeneration_message_data["media_ids"] = media_file_ids

    # Regular chat: disable special modes
    else:
        regeneration_message_data["image_generation_enabled"] = False
        regeneration_message_data["audio_transcription_enabled"] = False
        image_ids = await get_message_image_file_ids(preceding_user_message)
        regeneration_message_data["media_ids"] = list(
            dict.fromkeys((message_data.get("media_ids") or []) + image_ids)
        )
        # The picker is often empty by now (a chat switch clears it), so the
        # turn's own files are what the regenerated reply must read. Search
        # still covers documents, and spreadsheets also go to the sandbox.
        if not any(message_data.get(key) for key in SOURCE_KEYS):
            documents = await get_message_document_files(preceding_user_message)
            regeneration_message_data["embedding_ids"] = [doc.id for doc in documents]

    return llm, regeneration_message_data
