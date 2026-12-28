"""Socket.IO transport for the platform assistant.

Client → server:
    send_message {threadId, message, path, notificationId?}   ack {ok} or {error}
    stop_generation {}                       cancels the in-flight answer

Server → client, all on the ``assistant`` event, discriminated by ``type``:
    assistant_turn_started {question, reply}
    assistant_stream       {messageId, content}   cumulative text
    tool_call_*            the shared tool-loop lifecycle events
    assistant_message      {message}              the persisted final reply
    assistant_error        {code, message}
"""

import asyncio
import logging
from typing import Any, Dict, Optional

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
    AssistantUnavailable,
)
from assistant.services.turn_service import AssistantTurnService
from conversations.socket_server import sio
from core.utils.db import db_reconnect_on_stale
from users.sso import user_for_access_token

logger = logging.getLogger(__name__)

UNAVAILABLE_MESSAGE = "The assistant is unavailable right now. Please try again later."
THREAD_GONE_MESSAGE = "This is no longer there. Ask again in a new chat."


def _may_still_ask(user) -> bool:
    """The account may have been turned off since it connected."""
    accounts = get_user_model().objects.filter(is_active=True, is_deleted=False)
    return db_reconnect_on_stale(accounts.filter(pk=user.pk).exists)()


class AssistantNamespace(socketio.AsyncNamespace):
    def __init__(self) -> None:
        super().__init__(namespace=SOCKET_NAMESPACE)
        self.turns = AssistantTurnService()
        self.users: Dict[str, Any] = {}
        self.tasks: Dict[str, asyncio.Task] = {}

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
        task = self.tasks.pop(sid, None)
        if task and not task.done():
            task.cancel()

    async def on_send_message(self, sid: str, data: Any) -> dict:
        user = self.users.get(sid)
        if user is None or not await sync_to_async(_may_still_ask)(user):
            return {"error": "Not authenticated"}
        if await sync_to_async(running_assessment_for)(user):
            return {"error": str(ASSESSMENT_LOCKED_MESSAGE)}
        if sid in self.tasks and not self.tasks[sid].done():
            return {"error": "The assistant is still answering."}
        serializer = AssistantSendSerializer(
            data=underscoreize(data) if isinstance(data, dict) else {}
        )
        if not serializer.is_valid():
            return {"error": "Invalid message", "details": serializer.errors}
        payload = serializer.validated_data
        self.tasks[sid] = asyncio.create_task(
            self._run_turn(
                sid,
                user,
                payload["thread_id"],
                payload["message"],
                payload["path"],
                payload["notification_id"],
            )
        )
        return {"ok": True}

    async def on_stop_generation(self, sid: str, data: Any = None) -> dict:
        task = self.tasks.get(sid)
        if task and not task.done():
            task.cancel()
        return {"ok": True}

    async def _run_turn(
        self,
        sid: str,
        user,
        thread_id: int,
        question: str,
        path: str,
        notification_id: Optional[int],
    ) -> None:
        async def emit(payload: Dict[str, Any]) -> None:
            await sio.emit(
                SOCKET_EVENT, camelize(payload), to=sid, namespace=SOCKET_NAMESPACE
            )

        try:
            turn = await self.turns.begin(
                user, thread_id, question, path, notification_id
            )
        except AssistantLimitReached as error:
            await emit(
                {
                    "type": "assistant_error",
                    "code": "daily_limit",
                    "message": str(error),
                }
            )
            return
        except AssistantThreadNotFound:
            await emit(
                {
                    "type": "assistant_error",
                    "code": "not_found",
                    "message": THREAD_GONE_MESSAGE,
                }
            )
            return
        except AssistantUnavailable as error:
            logger.error("[assistant] unavailable: %s", error)
            await emit(
                {
                    "type": "assistant_error",
                    "code": "unavailable",
                    "message": UNAVAILABLE_MESSAGE,
                }
            )
            return

        await emit(
            {
                "type": "assistant_turn_started",
                "question": await _serialize(turn.question),
                "reply": await _serialize(turn.reply),
            }
        )
        reply = await self.turns.complete(turn, user, path, emit)
        await emit({"type": "assistant_message", "message": await _serialize(reply)})

    @sync_to_async
    def _get_user(self, token: str):
        return db_reconnect_on_stale(user_for_access_token, token)


@sync_to_async
def _serialize(message) -> dict:
    # Serialising reads the message's proposals from the database.
    return AssistantMessageSerializer(message).data


assistant_namespace = AssistantNamespace()
