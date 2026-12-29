"""Generation configuration DTO for LLM requests."""

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class GenerationConfig:
    """Configuration for LLM generation parameters.

    Controls how the LLM generates responses including temperature,
    token limits, and special features like web search.

    Attributes:
        temperature: Sampling temperature (0.0 = deterministic, 1.0 = creative)
        effort: Optional model effort override for effort-capable models
        max_tokens: Maximum tokens in response
        prompt_id: Custom prompt template ID
        system_prompt: Server-chosen system prompt; when set (even empty) the
            saved prompt behind ``prompt_id`` is not used
        web_search_enabled: Enable web search tool
        web_fetch_enabled: Enable Claude web fetch for explicit URLs/PDFs
        code_sandbox_enabled: Let OpenAI or Claude run Python on the full-text files
        held_tools: Provider tools the model must ask the user for before using
        image_generation_enabled: Enable image generation
        image_generation_settings: Image settings (size, quality)
        audio_transcription_enabled: Enable audio transcription (Whisper)
        audio_transcription_settings: Whisper settings (language)
        structured_spec: JSON schema for structured output
        artifacts_enabled: Enable artifact generation for long-form content
    """

    temperature: float = 0.7
    effort: Optional[str] = None
    max_tokens: int = 8000
    prompt_id: Optional[str] = None
    system_prompt: Optional[str] = None
    web_search_enabled: bool = False
    web_fetch_enabled: bool = False
    code_sandbox_enabled: bool = False
    held_tools: Tuple[str, ...] = ()
    image_generation_enabled: bool = False
    image_generation_settings: Optional[Dict[str, Any]] = None
    audio_transcription_enabled: bool = False
    audio_transcription_settings: Optional[Dict[str, Any]] = None
    structured_spec: Optional[Dict[str, Any]] = None
    artifacts_enabled: bool = False

    def __post_init__(self):
        """Validate generation parameters."""
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError(
                f"Temperature must be between 0.0 and 2.0, got {self.temperature}"
            )
        if self.max_tokens <= 0:
            raise ValueError(f"max_tokens must be positive, got {self.max_tokens}")

    def is_image_generation_request(self) -> bool:
        """Check if this is an image generation request."""
        return self.image_generation_enabled

    def is_audio_transcription_request(self) -> bool:
        """Check if this is an audio transcription request."""
        return self.audio_transcription_enabled

    def is_artifact_request(self) -> bool:
        """Check if this is an artifact generation request."""
        return self.artifacts_enabled
