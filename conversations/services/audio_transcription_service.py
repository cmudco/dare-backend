"""
Audio Transcription Service

Handles audio file transcription using Whisper API or other transcription services.
Saves transcriptions as structured data that can be displayed in conversations.
"""

import logging
from typing import AsyncIterator, Dict, Optional

from core.services.whisper_service import WhisperService
from files.models import File

logger = logging.getLogger(__name__)

# Diarization model identifier
DIARIZE_MODEL = "gpt-4o-transcribe-diarize"

# Diarization model max duration (1400 seconds, use 1300 to be safe)
DIARIZE_MAX_DURATION_SECONDS = 1300


class AudioTranscriptionService:
    """Service for handling audio file transcription."""

    @staticmethod
    async def transcribe_file_parts(
        file_obj: File, model: str, payer, language: Optional[str] = None
    ) -> AsyncIterator[str]:
        """Transcribe an audio or video file, piece by piece when it is long.

        Args:
            file_obj: The file to transcribe
            model: Transcription model to use
            payer: User whose DARE wallet is charged
            language: Optional language code (e.g., 'en', 'es', 'fr')
        """
        whisper_service = await WhisperService.for_platform(payer)
        if model == DIARIZE_MODEL:
            # chunking_strategy is required for diarized audio over 30 seconds.
            async for part in whisper_service.transcribe_parts(
                file_obj.file.path,
                model,
                language,
                max_seconds=DIARIZE_MAX_DURATION_SECONDS,
                response_format="diarized_json",
                chunking_strategy="auto",
            ):
                yield AudioTranscriptionService._format_diarized_response(part)
            return
        async for part in whisper_service.transcribe_parts(
            file_obj.file.path, model, language
        ):
            yield part

    @staticmethod
    def _format_diarized_response(response) -> str:
        """
        Format diarized JSON response into readable text with speaker labels.
        
        Args:
            response: Diarized response from OpenAI API
            
        Returns:
            Formatted text with speaker labels
        """
        try:
            # Handle response object or dict
            if hasattr(response, 'model_dump'):
                data = response.model_dump()
            elif hasattr(response, 'to_dict'):
                data = response.to_dict()
            elif isinstance(response, dict):
                data = response
            else:
                # If response is just text, return as-is
                return str(response)
            
            # Extract segments with speaker labels
            segments = data.get('segments', [])
            if not segments:
                # Fallback to text field if no segments
                return data.get('text', str(response))
            
            formatted_lines = []
            current_speaker = None
            current_text = []
            
            for segment in segments:
                speaker = segment.get('speaker', 'Unknown')
                text = segment.get('text', '').strip()
                
                if speaker != current_speaker:
                    # Output previous speaker's text
                    if current_speaker is not None and current_text:
                        formatted_lines.append(f"[{current_speaker}]: {' '.join(current_text)}")
                    current_speaker = speaker
                    current_text = [text] if text else []
                else:
                    if text:
                        current_text.append(text)
            
            # Output last speaker's text
            if current_speaker is not None and current_text:
                formatted_lines.append(f"[{current_speaker}]: {' '.join(current_text)}")
            
            return '\n\n'.join(formatted_lines) if formatted_lines else data.get('text', '')
            
        except Exception as e:
            logger.warning(f"Failed to parse diarized response: {e}")
            # Fallback: try to get text directly
            if hasattr(response, 'text'):
                return response.text
            return str(response)

    @staticmethod
    def format_transcription_for_display(transcription: Dict) -> str:
        """
        Format transcription result for display in conversation.

        Args:
            transcription: Transcription result dictionary

        Returns:
            Formatted string for display
        """
        file_name = transcription.get('file_name', 'Unknown')
        language = transcription.get('language', 'auto')
        text = transcription.get('text', '')
        model = transcription.get('model', 'whisper-1')

        formatted = f"**Transcription of `{file_name}`**\n\n"
        if model == DIARIZE_MODEL:
            formatted += "*Speaker Diarization Enabled*\n\n"
        if language and language != 'auto':
            formatted += f"*Language: {language}*\n\n"
        formatted += f"{text}"

        return formatted
