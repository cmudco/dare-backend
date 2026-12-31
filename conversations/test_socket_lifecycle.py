from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from conversations.namespaces.chat import ChatNamespace
from conversations.namespaces.workflow import WorkflowNamespace


class ChatNamespaceDisconnectTests(SimpleTestCase):
    async def test_disconnect_drops_only_this_sockets_coordinators(self):
        namespace = ChatNamespace()
        namespace.sessions["socket-id"] = {
            "user": SimpleNamespace(id=7),
            "subscriptions": {"conversation-a", "conversation-b"},
            "is_public": False,
        }
        namespace.coordinators = {
            "socket-id_conversation-a": object(),
            "socket-id_conversation-b": object(),
            "other-socket_conversation-a": object(),
        }

        await namespace.on_disconnect("socket-id", "transport close")

        self.assertEqual(namespace.sessions, {})
        self.assertEqual(list(namespace.coordinators), ["other-socket_conversation-a"])

    async def test_unsubscribing_only_leaves_a_chat_the_socket_joined(self):
        namespace = ChatNamespace()
        namespace.sessions["socket-id"] = {
            "user": SimpleNamespace(id=7),
            "subscriptions": {"joined"},
        }
        namespace.coordinators = {"socket-id_joined": object()}

        with patch("conversations.namespaces.chat.sio", AsyncMock()) as sio:
            for conversation_id in ("elsewhere", "joined"):
                await namespace.on_unsubscribe_conversation(
                    "socket-id", {"conversationId": conversation_id}
                )

        sio.leave_room.assert_awaited_once_with(
            "socket-id", "conversation_joined", namespace="/chat"
        )
        self.assertEqual(namespace.coordinators, {})

    async def test_disconnect_accepts_legacy_call_without_reason(self):
        namespace = ChatNamespace()
        namespace.sessions["socket-id"] = {
            "user": None,
            "subscriptions": set(),
            "is_public": True,
        }

        await namespace.on_disconnect("socket-id")

        self.assertEqual(namespace.sessions, {})


class WorkflowNamespaceDisconnectTests(SimpleTestCase):
    async def test_disconnect_accepts_socketio_reason(self):
        namespace = WorkflowNamespace()
        namespace.sessions["socket-id"] = {
            "user": SimpleNamespace(id=7),
            "subscriptions": set(),
        }

        await namespace.on_disconnect("socket-id", "transport close")

        self.assertEqual(namespace.sessions, {})
