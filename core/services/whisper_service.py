"""
OpenAI Whisper service for audio transcription, also of a video's sound.

Every transcription goes through ``WhisperService.transcribe_parts``, which charges for it.
"""

import asyncio
import base64
import logging
import tempfile
from decimal import Decimal
from typing import Any, AsyncIterator, Dict, Optional

from channels.db import database_sync_to_async
from openai import AsyncOpenAI

from billing.exceptions import PaymentRequiredError
from billing.holds import RunningCharge
from config import env
from conversations.constants import ErrorMessage, Provider
from core.helpers.speech_audio import SpeechPart, speech_parts
from core.services.api_key_service import get_provider_api_key
from core.services.billing_service import BillingService

logger = logging.getLogger(__name__)

# OpenAI takes files up to 25 MB, which is 54 minutes of our MP3.
MAX_PART_SECONDS = 50 * 60


class WhisperService:
    """Transcribes recordings for ``payer``, whose DARE wallet is charged by length."""

    def __init__(self, api_key: str, payer):
        self.client = AsyncOpenAI(api_key=api_key, base_url=env.TRANSCRIPTION_BASE_URL)
        self.payer = payer

    @classmethod
    async def for_platform(cls, payer) -> "WhisperService":
        """The deployment's transcription endpoint (OpenAI unless configured)."""
        api_key = env.TRANSCRIPTION_API_KEY
        return cls(api_key or await get_provider_api_key(Provider.OPENAI.value), payer)

    async def transcribe(
        self, path: str, model: Optional[str] = None, language: Optional[str] = None
    ) -> str:
        """The whole transcript of the audio or video recording at ``path``."""
        return " ".join(
            [part async for part in self.transcribe_parts(path, model, language)]
        )

    async def transcribe_parts(
        self,
        path: str,
        model: Optional[str] = None,
        language: Optional[str] = None,
        max_seconds: int = MAX_PART_SECONDS,
        **options,
    ) -> AsyncIterator[Any]:
        """Transcribe a recording's pieces side by side, and give them in order.

        Each is charged as it is handed over, so nobody pays for text that a failed
        piece before it keeps back.

        Raises:
            PaymentRequiredError: The payer's credit doesn't cover its whole length.
        """
        params = {
            "model": model or env.TRANSCRIPTION_MODEL,
            "response_format": "text",
            **options,
        }
        if language:
            params["language"] = language
        charge = RunningCharge(self.payer)
        with tempfile.TemporaryDirectory() as folder:
            parts = await asyncio.to_thread(speech_parts, path, folder, max_seconds)
            price = self._price(sum(part.seconds for part in parts))
            jobs: list[asyncio.Task] = []
            try:
                if price and not await database_sync_to_async(charge.begin)(
                    price, minimum=price
                ):
                    raise PaymentRequiredError(
                        ErrorMessage.INSUFFICIENT_CREDITS, code="INSUFFICIENT_CREDITS"
                    )
                jobs = [
                    asyncio.create_task(self._transcribe_part(part, params))
                    for part in parts
                ]
                for part, job in zip(parts, jobs):
                    transcript = await job
                    await database_sync_to_async(BillingService.record_transcription)(
                        self.payer,
                        params["model"],
                        part.seconds,
                        self._price(part.seconds),
                    )
                    yield transcript
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                await database_sync_to_async(charge.end)()

    async def _transcribe_part(self, part: SpeechPart, params: Dict[str, Any]) -> Any:
        with open(part.path, "rb") as speech:
            return await self.client.audio.transcriptions.create(
                file=("speech.mp3", speech), **params
            )

    @staticmethod
    def _price(seconds: float) -> Decimal:
        return Decimal(str(seconds)) / 60 * env.TRANSCRIPTION_PRICE_PER_MINUTE

    async def transcribe_video(
        self, video_data: Dict, language: Optional[str] = None
    ) -> Optional[str]:
        """
        Transcribe audio from a video file.

        Args:
            video_data: Dictionary with 'preview' (base64 data URL) and 'name'
            language: Optional language code (e.g., 'en', 'es')

        Returns:
            Transcribed text or None if transcription fails
        """
        try:
            video = base64.b64decode(video_data.get("preview", "").split(",")[-1])
            return await self.transcribe_bytes(video, language)
        except Exception as e:
            logger.error(f"Error transcribing video audio: {str(e)}")
            return None

    async def transcribe_bytes(self, recording: bytes, language: Optional[str] = None):
        """Transcribe an audio or video recording held in memory."""
        with tempfile.NamedTemporaryFile() as file:
            file.write(recording)
            file.flush()
            return await self.transcribe(file.name, language=language)

    async def transcribe_multiple_videos(
        self, videos: list[Dict], language: Optional[str] = None
    ) -> Dict[str, Optional[str]]:
        """
        Transcribe audio from multiple videos.

        Args:
            videos: List of video dictionaries with 'preview' and 'name'
            language: Optional language code

        Returns:
            Dictionary mapping video names to transcriptions
        """
        transcriptions = {}

        for video in videos:
            video_name = video.get("name", "unknown")
            transcription = await self.transcribe_video(video, language)
            transcriptions[video_name] = transcription

        return transcriptions
