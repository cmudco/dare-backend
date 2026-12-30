"""
Socket.IO Server Configuration

This module creates and configures the Socket.IO async server
with Redis manager for horizontal scaling support.

The server is ASGI-compatible and wraps the existing Django app.
"""

from functools import lru_cache
from typing import Any, Dict

import socketio
from django.conf import settings

# Build Redis URL using the same config as Django Channels
# This ensures Socket.IO uses the same Redis instance
REDIS_HOST = getattr(settings, 'REDIS_HOST', '127.0.0.1')
REDIS_PORT = getattr(settings, 'REDIS_PORT', 6379)
REDIS_DB = getattr(settings, 'REDIS_DB', 1)
REDIS_PASSWORD = getattr(settings, 'REDIS_PASSWORD', '')

if REDIS_PASSWORD:
    redis_url = f"redis://:{REDIS_PASSWORD}@{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"
else:
    redis_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"

# Create Redis client manager for horizontal scaling
# This allows multiple Daphne/Uvicorn instances to share state
mgr = socketio.AsyncRedisManager(redis_url)

# Create async Socket.IO server
sio = socketio.AsyncServer(
    async_mode='asgi',
    client_manager=mgr,
    cors_allowed_origins='*',  # TODO: Configure for production
    logger=True,
    engineio_logger=False,  # Set to True for debugging
    ping_interval=25,       # Send ping every 25 seconds
    ping_timeout=20,        # Disconnect after 20 seconds without pong
    max_http_buffer_size=10 * 1024 * 1024,  # 10MB max message size
)


@lru_cache(maxsize=1)
def _publisher() -> socketio.RedisManager:
    """One write-only manager per process, made on first use."""
    return socketio.RedisManager(redis_url, write_only=True)


def publish(
    event: str, data: Dict[str, Any], *, room: str, namespace: str = "/chat"
) -> None:
    """Emit from a worker or other synchronous code; Redis carries it to the server."""
    _publisher().emit(event, data, room=room, namespace=namespace)


def is_watched(conversation_id: str) -> bool:
    """Whether a browser has the chat open, as far as this server process knows."""
    room = f"conversation_{conversation_id}"
    return any(True for _ in sio.manager.get_participants("/chat", room))


def register_namespaces():
    """
    Register all Socket.IO namespaces.

    This function is called after all namespace modules are imported
    to avoid circular import issues.
    """
    from assistant.namespace import assistant_namespace
    from conversations.namespaces.chat import chat_namespace
    from conversations.namespaces.workflow import workflow_namespace

    sio.register_namespace(chat_namespace)
    sio.register_namespace(workflow_namespace)
    sio.register_namespace(assistant_namespace)
