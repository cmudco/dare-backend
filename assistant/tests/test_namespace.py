"""A question comes in through the socket, and always gets an answer or a reason."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync, sync_to_async
from django.utils import timezone

from assistant.constants import AssistantMessageStatus
from assistant.models import AssistantMessage
from assistant.namespace import AssistantNamespace, sio
from assistant.services.thread_service import new_chat, recent_messages
from assistant.tests.test_assistant import AssistantTestCase
from conversations.services.tool_loop_service import ToolLoopResult


class SocketQuestionTests(AssistantTestCase):
    def setUp(self):
        super().setUp()
        self.thread = new_chat(self.user)
        self.namespace = AssistantNamespace()
        self.namespace.users["sid"] = self.user
        self.loop = self.namespace.turns.tool_loop
        self.loop.run = AsyncMock(return_value=ToolLoopResult(text="You have two."))

    def ask(self, meanwhile=None):
        """The types of the events that follow a question."""

        async def send():
            asked = {"threadId": self.thread.pk, "message": "Which?", "path": "/"}
            ack = await self.namespace.on_send_message("sid", asked)
            self.assertEqual(ack, {"ok": True})
            if meanwhile:
                await meanwhile()
            await self.namespace.tasks["sid"]

        with patch.object(sio, "emit", AsyncMock()) as emit:
            async_to_sync(send)()
        return [call.args[1]["type"] for call in emit.await_args_list]

    def reply_status(self):
        return AssistantMessage.active_objects.latest("id").status

    def test_a_question_is_answered(self):
        self.assertEqual(self.ask(), ["assistant_turn_started", "assistant_message"])
        self.assertEqual(self.reply_status(), AssistantMessageStatus.COMPLETED)

    def test_a_reply_still_being_written_is_not_cut_off_by_opening_its_chat(self):
        shown = []

        async def answer(*args, **kwargs):
            # Longer ago than a new reply is given to have its first beat.
            await AssistantMessage.objects.aupdate(
                created_at=timezone.now() - timedelta(minutes=1)
            )
            await asyncio.sleep(0.2)
            messages = await sync_to_async(recent_messages)(self.thread)
            shown.append(messages[-1].status)
            return ToolLoopResult(text="You have two.")

        self.loop.run.side_effect = answer
        self.ask()
        self.assertEqual(shown, [AssistantMessageStatus.STREAMING])

    def test_a_failure_at_any_point_is_told(self):
        for name in ("begin", "complete"):
            with (
                self.subTest(name),
                patch.object(self.namespace.turns, name, side_effect=RuntimeError),
                self.assertLogs("assistant.namespace", "ERROR"),
            ):
                self.assertEqual(self.ask()[-1], "assistant_error")

    def test_an_account_turned_off_meanwhile_is_refused(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertEqual(self.ask(), ["assistant_error"])
        self.loop.run.assert_not_awaited()

    def test_stop_ends_the_answer_and_not_the_reply(self):
        async def stop():
            await self.namespace.on_stop_generation("sid")

        async def stop_later():
            while not self.loop.run.await_count:
                await asyncio.sleep(0)
            await stop()

        async def endless(*args, **kwargs):
            await asyncio.Event().wait()

        self.loop.run.side_effect = endless
        for pressed in (stop, stop_later):
            with self.subTest(pressed.__name__):
                self.assertEqual(
                    self.ask(pressed), ["assistant_turn_started", "assistant_message"]
                )
                self.assertEqual(self.reply_status(), AssistantMessageStatus.STOPPED)
