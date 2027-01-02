import json
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase, override_settings

from conversations.constants import ErrorCode, SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services import generation_registry, message_coordinator
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_validation_service import MessageValidationService
from conversations.services.tool_loop_binding import ChatStreamSink
from users.models import User


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
@patch.object(message_coordinator, "get_chat_dispatch_credentials", AsyncMock())
class EditMessageTests(TransactionTestCase):
    """An edit rewrites the latest question in place and answers it again."""

    def setUp(self):
        self.user = User.objects.create_user(
            email="edit@example.test", password="test-only"
        )
        self.old_model = self._llm("old")
        self.new_model = self._llm("new")
        self.conversation = Conversation.active_objects.create(
            user=self.user, title="Capitals"
        )
        self.question = self._message(SenderType.PLAYER, "Capital of Ohio?")
        self.reply = self._message(SenderType.AI_ASSISTANT, "Columbus.")

        self.coordinator = MessageCoordinator(
            conversation=self.conversation, user=self.user, send_callback=AsyncMock()
        )
        self.coordinator.stream_ai_response = AsyncMock()
        self.has_credits = AsyncMock(return_value=True)
        self.coordinator.billing_service.check_sufficient_credits = self.has_credits

    @staticmethod
    def _llm(name):
        return LLM.objects.create(
            name=name,
            identifier=name,
            provider="claude",
            input_token_rate_per_million=1,
            output_token_rate_per_million=1,
        )

    def _message(self, sender_type, text):
        return Message.active_objects.create(
            conversation=self.conversation,
            sender_type=sender_type,
            message=text,
            llm=self.old_model,
        )

    def _edit(self, message, text):
        async_to_sync(self.coordinator.handle_edit_message)(
            MessageValidationService.validate_and_parse(
                {
                    "message_id": message.id,
                    "message": text,
                    "model_id": str(self.new_model.id),
                }
            )
        )

    def _regenerate(self):
        async_to_sync(self.coordinator.handle_regenerate_response)(
            MessageValidationService.validate_and_parse({"message_id": self.reply.id})
        )

    def _sent(self):
        return [
            json.loads(call.args[0])
            for call in self.coordinator.send_callback.await_args_list
        ]

    def test_a_reply_answered_again_can_show_what_the_model_thinks(self):
        send = AsyncMock()

        async def think(message_obj, **_):
            await ChatStreamSink(message_obj, send, True).thinking("", "Salt Lake…")

        self.coordinator.stream_ai_response = think
        for answer_again in (
            self._regenerate,
            lambda: self._edit(self.question, "Capital of Utah?"),
        ):
            send.reset_mock()
            answer_again()
            self.assertEqual(send.await_args.args[0]["thinkingSummary"], "Salt Lake…")

    def test_rewrites_the_question_and_answers_over_the_old_reply(self):
        self._edit(self.question, "Capital of Utah?")

        self.question.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.question.message, "Capital of Utah?")
        self.assertEqual(self.question.original_message, "Capital of Ohio?")
        self.assertTrue(self.question.is_edited)
        self.assertEqual(self.reply.original_message, "Columbus.")
        self.assertEqual(self.reply.llm, self.new_model)
        self.assertEqual(self.conversation.messages.count(), 2)

        turn = self.coordinator.stream_ai_response.await_args.kwargs
        self.assertEqual(turn["message_obj"].id, self.reply.id)
        self.assertEqual(turn["message_data"]["message"], "Capital of Utah?")
        self.assertTrue(turn["regenerate"])
        self.assertEqual(
            [(event["type"], event["id"]) for event in self._sent()],
            [("edit_message", self.question.id), ("message", self.reply.id)],
        )

    def _skills_answered_with(self, saved):
        """What an edit and a regenerate use of the skill saved with the question."""
        Message.active_objects.filter(pk=self.question.pk).update(skill=saved)
        used = []
        for answer_again in (
            lambda: self._edit(self.question, "Capital of Utah?"),
            self._regenerate,
        ):
            answer_again()
            turn = self.coordinator.stream_ai_response.await_args.kwargs
            used.append(turn["message_data"].get("skill"))
        self.question.refresh_from_db()
        self.assertEqual(self.question.skill, saved)
        return used

    def test_a_saved_question_is_answered_again_with_its_own_skill(self):
        self.assertEqual(self._skills_answered_with("visual"), ["visual"] * 2)
        # One that has left the library since.
        self.assertEqual(self._skills_answered_with("poster"), [None] * 2)

    def test_an_assessment_can_take_the_skill_out(self):
        def without_artifacts(user, conversation, message_data):
            del message_data["skill"]

        with patch.object(message_coordinator, "gate_turn", without_artifacts):
            self.assertEqual(self._skills_answered_with("visual"), [None] * 2)

    def test_a_new_message_keeps_the_skill_it_was_sent_with(self):
        async_to_sync(self.coordinator.handle_new_message)(
            MessageValidationService.parse_new_message(
                {
                    "message": "Draw the states",
                    "model_id": str(self.new_model.id),
                    "skill": "visual",
                }
            )
        )

        question = self.conversation.messages.get(message="Draw the states")
        self.assertEqual(question.skill, "visual")
        self.assertEqual([event["skill"] for event in self._sent()], ["visual", None])

    def test_a_second_edit_keeps_the_first_version(self):
        self._edit(self.question, "Capital of Utah?")
        self._edit(self.question, "Capital of Iowa?")

        self.question.refresh_from_db()
        self.assertEqual(self.question.message, "Capital of Iowa?")
        self.assertEqual(self.question.original_message, "Capital of Ohio?")

    def test_starts_a_new_reply_when_the_old_one_was_deleted(self):
        Message.active_objects.filter(pk=self.reply.pk).update(is_deleted=True)

        self._edit(self.question, "Capital of Utah?")

        turn = self.coordinator.stream_ai_response.await_args.kwargs
        self.assertNotEqual(turn["message_obj"].id, self.reply.id)
        self.assertEqual(turn["message_obj"].llm, self.new_model)
        self.assertFalse(turn["regenerate"])

    def test_an_older_message_is_refused(self):
        self._message(SenderType.PLAYER, "And of Texas?")

        self._edit(self.question, "Capital of Utah?")

        self.assertEqual(self._sent()[0]["errorCode"], ErrorCode.INVALID_EDIT)
        self._assert_unchanged()

    def test_a_reply_still_being_written_is_left_alone(self):
        with patch.object(
            generation_registry, "live_ids", AsyncMock(return_value={self.reply.id})
        ):
            self._edit(self.question, "Capital of Utah?")

        self.assertEqual(self._sent()[0]["errorCode"], ErrorCode.REPLY_RUNNING)
        self._assert_unchanged()

    def test_a_turn_that_cannot_be_paid_for_leaves_the_message_alone(self):
        self.has_credits.return_value = False

        self._edit(self.question, "Capital of Utah?")

        self.assertEqual(self._sent()[0]["errorCode"], ErrorCode.INSUFFICIENT_CREDITS)
        self._assert_unchanged()

    def _assert_unchanged(self):
        self.coordinator.stream_ai_response.assert_not_awaited()
        self.question.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.question.message, "Capital of Ohio?")
        self.assertFalse(self.question.is_edited)
        self.assertEqual(self.reply.message, "Columbus.")
