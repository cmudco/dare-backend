"""A picture a signed-out visitor attaches stays with the chat and with nobody else."""

import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings

from conversations.constants import SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services.message_coordinator import MessageCoordinator
from core.services.dtos import LLMDescriptor
from core.services.file_upload_service import FileUploadService
from core.services.llm_helpers.history_helpers import get_conversation_history
from core.test_image_chat import IMAGE
from files.models import File

COORDINATOR = "conversations.services.message_coordinator"


class VisitorPictureTests(TransactionTestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.media = Path(media.name)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def stored(self):
        return [path for path in self.media.rglob("*") if path.is_file()]

    def send_picture(self, user=None, images=(IMAGE,)):
        """A new chat whose first message came with pictures; no model answers it."""
        chat = Conversation.active_objects.create(
            user=user, bot_id=7, conversation_id=f"park-{user and user.pk}"
        )
        coordinator = MessageCoordinator(chat, user, "SocraticBots")
        model = LLMDescriptor.from_llm(LLM.objects.create(name="Test model"))
        with (
            patch.multiple(
                coordinator,
                _get_descriptor=AsyncMock(return_value=model),
                _refused_by_billing=AsyncMock(return_value=False),
                _run_generation=AsyncMock(),
                send_error=AsyncMock(),
            ),
            patch(f"{COORDINATOR}.generation_registry.mark_live", AsyncMock()),
            patch(
                f"{COORDINATOR}.should_generate_title", AsyncMock(return_value=False)
            ),
        ):
            async_to_sync(coordinator.handle_new_message)(
                {"message": "Which park?", "images": images}
            )
        return chat

    def test_a_visitors_picture_is_kept_without_an_owner_and_seen_later(self):
        chat = self.send_picture()

        picture = File.active_objects.get(chat_messages__conversation=chat)
        self.assertIsNone(picture.user)
        self.assertEqual(len(self.stored()), 1)
        for sender, text in (
            (SenderType.PLAYER, "What colour are its cliffs?"),
            (SenderType.AI_ASSISTANT, ""),
        ):
            Message.active_objects.create(
                conversation=chat, sender_type=sender, message=text
            )
        history = async_to_sync(get_conversation_history)(chat)
        self.assertIn(
            {"type": "image_url", "image_url": {"url": IMAGE["preview"]}},
            history[0]["content"],
        )

    def test_deleting_a_visitors_chat_deletes_its_pictures(self):
        self.send_picture().delete()

        self.assertFalse(File._base_manager.exists())
        self.assertEqual(self.stored(), [])

    def test_deleting_a_users_chat_keeps_the_picture_in_their_library(self):
        user = get_user_model().objects.create_user(
            email="ranger@example.test", password="test-only"
        )
        self.send_picture(user).delete()

        self.assertEqual(user.files.count(), 1)
        self.assertEqual(len(self.stored()), 1)

    def test_a_picture_that_cannot_be_saved_leaves_no_bytes(self):
        with patch.object(File, "save", side_effect=DatabaseError("refused")):
            self.send_picture()

        self.assertEqual(self.stored(), [])

    def test_a_picture_saved_before_one_that_fails_goes_with_the_chat(self):
        save = FileUploadService.save_base64_image
        with patch.object(
            FileUploadService,
            "save_base64_image",
            side_effect=[save(IMAGE["preview"], "a.png", "image/png"), DatabaseError],
        ):
            chat = self.send_picture(images=(IMAGE, IMAGE))
        self.assertEqual(len(self.stored()), 1)

        chat.delete()

        self.assertEqual(self.stored(), [])
