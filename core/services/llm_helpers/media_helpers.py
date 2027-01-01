"""
Media Helpers Module

Async functions for processing media files (video transcription, audio transcription, etc.)
for LLM context enrichment.
"""

import logging
from datetime import datetime
from typing import AsyncGenerator, Dict, List, Optional, Tuple

from conversations.services.audio_transcription_service import AudioTranscriptionService
from core.services.whisper_service import WhisperService

from .context_helpers import (
    build_transcription_context,
    insert_context_before_last_user_message,
)
from .db_helpers import get_audio_or_video_files

logger = logging.getLogger(__name__)


async def add_video_transcriptions_to_messages(
    media_items: List[Dict], messages: List[Dict], payer
) -> List[Dict]:
    """
    Add video transcriptions to message context for LLMs.

    Extracts and transcribes audio from videos, then adds the transcriptions
    to the message context so LLMs have access to the spoken content.

    Args:
        media_items: List of media dicts with 'preview', 'type', 'name'
        messages: List of message dictionaries
        payer: User whose DARE wallet is charged

    Returns:
        Updated messages list with video transcriptions added
    """
    videos = [item for item in media_items if item.get("type", "").startswith("video/")]

    if not videos:
        return messages

    try:
        whisper_service = await WhisperService.for_platform(payer)

        transcriptions = await whisper_service.transcribe_multiple_videos(videos)

        context = build_transcription_context(transcriptions)
        if context:
            insert_context_before_last_user_message(messages, context)
            successful_count = len([t for t in transcriptions.values() if t])
            logger.info(f"Added transcriptions for {successful_count} video(s)")

    except Exception as e:
        logger.error(f"Error transcribing videos: {str(e)}")
        # Don't fail the entire request if transcription fails

    return messages


async def execute_audio_transcription(
    media_ids: List[int],
    owner_ids: List[int],
    llm_identifier: str,
    payer,
    audio_transcription_settings: Optional[Dict] = None,
) -> AsyncGenerator[Tuple[str, Optional[Dict]], None]:
    """
    Execute audio transcription request with streaming support.

    Like every other reply, chunks are new text only: the caller appends them.
    Large files split into parts stream each part as it completes.

    Args:
        media_ids: List of media file IDs to transcribe
        owner_ids: Users whose files may be read
        llm_identifier: Model identifier (e.g., 'whisper-1')
        payer: User whose DARE wallet is charged
        audio_transcription_settings: Optional settings dict with 'language', 'stream_chunks'

    Yields:
        Tuple of (chunk: str, usage: Dict) where usage contains:
        - For intermediate chunks: None
        - For final chunk: {"transcription_result": {...}}
    """
    media_files = await get_audio_or_video_files(media_ids, owner_ids)

    if not media_files:
        yield "Error: No audio or video files found. Please upload an audio/video file to transcribe.", None
        return

    settings = audio_transcription_settings or {}
    language = settings.get("language", "auto")
    language = None if language == "auto" else language
    enable_streaming = settings.get("stream_chunks", True)

    final_transcription = None
    streamed = False

    for media_file in media_files:
        texts = []
        try:
            async for text in AudioTranscriptionService.transcribe_file_parts(
                media_file, llm_identifier, payer, language
            ):
                texts.append(text)
                if not enable_streaming:
                    continue
                if len(texts) > 1:
                    yield f" {text}", None
                    continue
                separator = "\n\n" if streamed else ""
                streamed = True
                yield (
                    f"{separator}**Transcription of `{media_file.name}`**\n\n{text}",
                    None,
                )
        except Exception as e:
            logger.exception(f"Error transcribing media file {media_file.id}: {str(e)}")
            yield f"Error transcribing {media_file.name}: {str(e)}", None
            return
        if not any(texts):
            yield f"No speech was found in {media_file.name}.", None
            return
        final_transcription = {
            "text": " ".join(texts),
            "language": language or "auto",
            "model": llm_identifier,
            "file_id": media_file.id,
            "file_name": media_file.name,
            "file_size": media_file.size,
            "media_type": media_file.media_type,
            "transcribed_at": datetime.now().isoformat(),
        }

    usage_data = {**final_transcription, "transcription_result": final_transcription}
    if streamed:
        yield "", usage_data
    else:
        yield (
            AudioTranscriptionService.format_transcription_for_display(
                final_transcription
            ),
            usage_data,
        )
