"""Replies a restart cut off are closed, and their user told, while nobody looks."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from conversations.constants import (
    ConversationSource,
    ErrorMessage,
    SenderType,
    ToolCallStatus,
)
from conversations.models import Conversation, Message, MessageToolCall
from conversations.services import generation_registry, interrupted_replies
from conversations.services.interrupted_replies import (
    INTERRUPTED_REPLY,
    STILL_NEWS,
    close_interrupted_replies,
)
from conversations.services.reply_news import announce_approval_needed
from core.services.tool_loop.policy import ProposedCall
from files.models import File
from notifications.models import Notification
from notifications.services import waiting_for


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class InterruptedRepliesTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="interrupted@example.com", password="x"
        )
        self.chat = Conversation.active_objects.create(user=self.user, title="Zion")
        self.addCleanup(cache.clear)

    def reply(self, text="", chat=None):
        return Message.active_objects.create(
            conversation=chat or self.chat,
            sender_type=SenderType.AI_ASSISTANT,
            message=text,
        )

    def still_running(self, reply):
        cache.set(generation_registry._live_key(reply.pk), str(self.chat.pk))

    def sweep(self, meanwhile=lambda _seconds: None):
        with patch.object(
            interrupted_replies.time, "sleep", side_effect=meanwhile
        ), self.captureOnCommitCallbacks(execute=True):
            return close_interrupted_replies()

    def test_only_a_reply_that_lost_its_turn_is_closed(self):
        lost, running, answered, drawn, long_ago = (
            self.reply(text) for text in ("", "", "Take the shuttle.", "", "")
        )
        self.still_running(running)
        drawn.files.add(File.active_objects.create(user=self.user, name="park.png"))
        Message._base_manager.filter(pk=long_ago.pk).update(
            created_at=timezone.now() - STILL_NEWS - timedelta(minutes=1)
        )

        self.assertEqual(self.sweep(), 1)
        self.assertEqual(self.sweep(), 0)

        for reply, text in (
            (lost, INTERRUPTED_REPLY),
            (running, ""),
            (answered, "Take the shuttle."),
            (drawn, ""),
            (long_ago, ""),
        ):
            reply.refresh_from_db()
            self.assertEqual(reply.message, text)
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.last_error["message"], ErrorMessage.INTERRUPTED)
        told = Notification.objects.get()
        self.assertEqual(told.title, "Your reply in “Zion” didn't finish")
        self.assertEqual(told.action_url, f"/conversation/{self.chat.conversation_id}")

    def test_a_server_that_was_only_busy_keeps_its_reply(self):
        reply = self.reply()
        self.assertEqual(self.sweep(lambda _seconds: self.still_running(reply)), 0)
        reply.refresh_from_db()
        self.assertEqual(reply.message, "")

    def test_a_reply_that_starts_between_the_two_looks_is_left_alone(self):
        self.reply()
        begun = []
        self.assertEqual(self.sweep(lambda _seconds: begun.append(self.reply())), 1)
        begun[0].refresh_from_db()
        self.assertEqual(begun[0].message, "")

    def test_a_copy_leaves_out_what_is_still_being_written(self):
        self.reply("Take the shuttle.")
        drawn = self.reply()
        drawn.files.add(File.active_objects.create(user=self.user, name="park.png"))
        self.reply()
        copy = self.chat.clone()
        self.assertEqual(
            [(m.message, m.files.count()) for m in copy.messages.order_by("pk")],
            [("Take the shuttle.", 0), ("", 1)],
        )

    def test_what_the_lost_reply_asked_for_is_no_longer_asked(self):
        reply = self.reply()
        call = MessageToolCall.objects.create(
            message=reply,
            tool_call_id="c1",
            server_slug="scite",
            tool_name="scite__search",
            status=ToolCallStatus.AWAITING_CONFIRMATION,
        )
        asked = ProposedCall(
            id="c1",
            name="scite__search",
            origin="mcp",
            server_slug="scite",
            bare_name="search",
            arguments={},
            round_index=0,
        )
        announce_approval_needed(self.chat, reply.pk, [asked])
        self.assertTrue(waiting_for(self.user).exists())

        self.sweep()

        call.refresh_from_db()
        self.assertEqual(call.status, ToolCallStatus.CANCELLED)
        self.assertFalse(waiting_for(self.user).exists())

    def test_the_reply_of_a_tutor_is_closed_without_news(self):
        tutor = Conversation.active_objects.create(
            source=ConversationSource.SOCRATIC_BOTS
        )
        reply = self.reply(chat=tutor)
        self.assertEqual(self.sweep(), 1)
        reply.refresh_from_db()
        self.assertEqual(reply.message, INTERRUPTED_REPLY)
        self.assertFalse(Notification.objects.exists())
