"""Telling the browser about artifacts."""

from collections.abc import Awaitable, Callable
from typing import Any

from asgiref.sync import sync_to_async

from artifacts.api.serializers import ArtifactSerializer
from artifacts.models import Artifact
from common.casing import camelize_payload
from core.services.tool_loop.binding import ArtifactHost


async def send_artifact(
    event_type: str,
    artifact: Artifact,
    host: ArtifactHost,
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    """Send a version that was just saved, in the shape the REST list gives it."""
    data = await sync_to_async(lambda: ArtifactSerializer(artifact).data)()
    await send({"type": event_type, **host.event_context, **camelize_payload(data)})
