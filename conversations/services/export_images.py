"""Images attached to a message, inlined so a PDF export can show them."""

import base64
import logging
from typing import Iterable, List

from core.services.image_formats import to_provider_image
from files.models import File

logger = logging.getLogger(__name__)


def image_data_urls(files: Iterable[File]) -> List[str]:
    """A data URL for each image file, skipping files missing from storage."""
    urls = []
    for file in files:
        if not (file.file_type or "").startswith("image/"):
            continue
        try:
            with file.file.open("rb") as stored:
                data, mime_type = to_provider_image(stored.read(), file.file_type)
        except OSError as error:
            logger.warning("Export skipped image file %s: %s", file.id, error)
            continue
        urls.append(f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}")
    return urls
