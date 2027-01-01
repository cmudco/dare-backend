"""Reads uploaded recordings with ffmpeg."""

import logging
import math
import os
import subprocess
from dataclasses import dataclass

from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

# Real audio and video only. ffmpeg goes by a file's content and not by its name, and
# playlist formats (HLS, concat) would make it open other files on this server.
RECORDING_FORMATS = (
    "aac,aiff,amr,asf,avi,caf,flac,matroska,mov,mp3,mpeg,mpegts,ogg,wav,webm"
)
ONLY_RECORDINGS = (
    "-format_whitelist",
    RECORDING_FORMATS,
    "-protocol_whitelist",
    "file",
)


class UnreadableRecording(ValueError):
    """The file is not a recording ffmpeg can read."""

    def __init__(self) -> None:
        super().__init__(_("This recording could not be read."))


def _run(command: list[str]) -> str:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, errors="replace", check=True
        ).stdout.strip()
    except subprocess.CalledProcessError as error:
        logger.warning("%s refused a recording: %s", command[0], error.stderr[-500:])
        raise UnreadableRecording() from None


def _seconds(speech: str) -> float:
    """How long our own MP3 plays."""
    return float(
        _run(
            [
                "ffprobe",
                *("-v", "error", *ONLY_RECORDINGS),
                *("-show_entries", "format=duration"),
                *("-of", "default=noprint_wrappers=1:nokey=1", speech),
            ]
        )
    )


def _write_mp3(source: str, target: str, *part: str) -> None:
    _run(
        [
            "ffmpeg",
            *(*ONLY_RECORDINGS, "-i", source, *part, "-vn"),
            *("-acodec", "libmp3lame", "-ar", "16000", "-ac", "1", "-b:a", "64k"),
            *("-y", target),
        ]
    )


@dataclass(frozen=True)
class SpeechPart:
    """One piece of a recording's sound, as a small mono MP3 of our own."""

    path: str
    seconds: float


def speech_parts(recording: str, folder: str, max_seconds: int) -> list[SpeechPart]:
    """The sound of an uploaded recording in ``folder``, in pieces of ``max_seconds``.

    Lengths are measured on our own MP3: the one an upload states can be forged.
    """
    speech = os.path.join(folder, "speech.mp3")
    _write_mp3(recording, speech)
    whole = _seconds(speech)
    if whole <= max_seconds:
        return [SpeechPart(speech, whole)]
    parts = []
    for start in range(0, math.ceil(whole), max_seconds):
        path = os.path.join(folder, f"speech_{start}.mp3")
        _write_mp3(speech, path, "-ss", str(start), "-t", str(max_seconds))
        parts.append(SpeechPart(path, _seconds(path)))
    return parts
