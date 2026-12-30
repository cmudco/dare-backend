"""Socket.IO transport for the platform assistant.

Client → server:
    send_message {threadId, message, path, notificationId?}   ack {ok} or {error}
    stop_generation {}                       ends the answer under way

Server → client, all on the ``assistant`` event, discriminated by ``type``:
    assistant_turn_started {question, reply}
    assistant_stream       {messageId, content}   cumulative text
    tool_call_*            the shared tool-loop lifecycle events
    assistant_message      {message}              the persisted final reply
    assistant_error        {code, message}
"""

import asyncio
import logging
from typing import Any, Callable, Dict, Optional

import socketio
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from djangorestframework_camel_case.util import camelize, underscoreize

from assessments.constants import ASSESSMENT_LOCKED_MESSAGE
from assessments.services.participation import running_assessment_for
from assistant.api.serializers import (
    AssistantMessageSerializer,
    AssistantSendSerializer,
)
from assistant.constants import SOCKET_EVENT, SOCKET_NAMESPACE
from assistant.services.thread_service import (
    AssistantLimitReached,
    AssistantThreadNotFound,
)
from assistant.services.turn_service import AssistantTurnService
from conversations.socket_server import sio
from core.utils.db import db_reconnect_on_stale
from users.sso import user_for_access_token

logger = logging.getLogger(__name__)

UNAVAILABLE_MESSAGE = "The assistant is unavailable right now. Please try again later."
THREAD_GONE_MESSAGE = "This is no longer there. Ask again in a new chat."


def _refusal(user) -> Optional[str]:
    """Why the user may not ask anything now, if so."""
    accounts = get_user_model().objects.filter(is_active=True, is_deleted=False)
    if not accounts.filter(pk=user.pk).exists():
        return "Not authenticated"
    if running_assessment_for(user):
        return str(ASSESSMENT_LOCKED_MESSAGE)
    return None


def _error(code: str, message: str) -> Dict[str, str]:
    return {"type": "assistant_error", "code": code, "message": message}


class AssistantNamespace(socketio.AsyncNamespace):
    def __init__(self) -> None:
        super().__init__(namespace=SOCKET_NAMESPACE)
        self.turns = AssistantTurnService()
        self.users: Dict[str, Any] = {}
        self.tasks: Dict[str, asyncio.Task] = {}
        self.stops: Dict[str, asyncio.Event] = {}

    async def on_connect(self, sid: str, environ: dict, auth: Optional[dict] = None):
        token = (auth or {}).get("token")
        if not token:
            raise socketio.exceptions.ConnectionRefusedError("JWT token required")
        user = await self._get_user(token)
        if user is None:
            raise socketio.exceptions.ConnectionRefusedError("Invalid token")
        self.users[sid] = user
        return True

    async def on_disconnect(self, sid: str, reason: Optional[str] = None):
        self.users.pop(sid, None)
        self.stops.pop(sid, None)
        task = self.tasks.pop(sid, None)
        if task and not task.done():
            task.cancel()

    async def on_send_message(self, sid: str, data: Any) -> dict:
        user = self.users.get(sid)
        if user is None:
            return {"error": "Not authenticated"}
        if sid in self.tasks and not self.tasks[sid].done():
            return {"error": "The assistant is still answering."}
        serializer = AssistantSendSerializer(
            data=underscoreize(data) if isinstance(data, dict) else {}
        )
        if not serializer.is_valid():
            return {"error": "Invalid message", "details": serializer.errors}
        self.stops[sid] = asyncio.Event()
        self.tasks[sid] = asyncio.create_task(
            self._run_turn(sid, user, serializer.validated_data, self.stops[sid])
        )
        return {"ok": True}

    async def on_stop_generation(self, sid: str, data: Any = None) -> dict:
        if sid in self.stops:
            self.stops[sid].set()
        return {"ok": True}

    async def _run_turn(
        self, sid: str, user, asked: Dict[str, Any], stopped: asyncio.Event
    ) -> None:
        """Answer, or say why not: the app waits until it hears one of the two."""

        async def emit(payload: Dict[str, Any]) -> None:
            await sio.emit(
                SOCKET_EVENT, camelize(payload), to=sid, namespace=SOCKET_NAMESPACE
            )

        try:
            await self._answer(user, asked, stopped, emit)
        except AssistantLimitReached as error:
            await emit(_error("daily_limit", str(error)))
        except AssistantThreadNotFound:
            await emit(_error("not_found", THREAD_GONE_MESSAGE))
        except Exception:
            logger.exception("[assistant] a question got no answer")
            await emit(_error("unavailable", UNAVAILABLE_MESSAGE))

    async def _answer(
        self, user, asked: Dict[str, Any], stopped: asyncio.Event, emit: Callable
    ) -> None:
        refusal = await sync_to_async(db_reconnect_on_stale)(_refusal, user)
        if refusal is not None:
            await emit(_error("refused", refusal))
            return
        turn = await self.turns.begin(
            user,
            asked["thread_id"],
            asked["message"],
            asked["path"],
            asked["notification_id"],
        )
        await emit(
            {
                "type": "assistant_turn_started",
                "question": await _serialize(turn.question),
                "reply": await _serialize(turn.reply),
            }
        )
        reply = await self.turns.complete(turn, user, asked["path"], emit, stopped)
        await emit({"type": "assistant_message", "message": await _serialize(reply)})

    @sync_to_async
    def _get_user(self, token: str):
        return db_reconnect_on_stale(user_for_access_token, token)


@sync_to_async
def _serialize(message) -> dict:
    # Serialising reads the message's proposals from the database.
    return AssistantMessageSerializer(message).data


assistant_namespace = AssistantNamespace()
