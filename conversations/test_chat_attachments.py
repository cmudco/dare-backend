from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.models import Conversation
from conversations.services.chat_attachment_service import MISC_FOLDER_NAME
from files.constants import FileStatus
from files.models import File

User = get_user_model()

NOTE = b"Workshop budget: $4,200 for venue and catering."


def note(name="budget.txt", body=NOTE, content_type="text/plain"):
    return SimpleUploadedFile(name, body, content_type=content_type)


@patch("core.services.file_upload_service.enqueue")
class ChatAttachmentApiTests(TestCase):
    """Dropping documents into a chat."""

    def setUp(self):
        self.owner = User.objects.create_user(email="owner@example.com", password="pw")
        self.conversation = Conversation.active_objects.create(user=self.owner)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def attach(self, *uploads, conversation=None):
        conversation = conversation or self.conversation
        return self.client.post(
            f"/api/conversations/{conversation.conversation_id}/files/",
            {"files": list(uploads)},
            format="multipart",
        )

    def test_a_dropped_document_is_stored_unindexed_and_read_in_full(self, enqueue):
        response = self.attach(note())

        self.assertEqual(response.status_code, 201)
        file = File.active_objects.get(pk=response.data["files"][0]["id"])
        self.assertEqual(file.status, FileStatus.STORED)
        self.assertEqual(file.extracted_text.strip(), NOTE.decode())
        self.assertEqual(
            list(file.folders.values_list("name", flat=True)), [MISC_FOLDER_NAME]
        )
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.selected_file_ids, [file.id])
        self.assertEqual(response.data["selected_file_ids"], [file.id])
        enqueue.assert_not_called()

    def test_a_titled_chat_files_documents_under_its_title(self, enqueue):
        self.conversation.title = "Pittsburgh 311 analysis"
        self.conversation.save(update_fields=["title"])

        response = self.attach(note())

        file = File.active_objects.get(pk=response.data["files"][0]["id"])
        self.assertEqual(
            list(file.folders.values_list("name", flat=True)),
            ["Pittsburgh 311 analysis"],
        )

    def test_media_is_refused_and_nothing_is_saved(self, enqueue):
        response = self.attach(
            note(), note("photo.png", b"\x89PNG\r\n", content_type="image/png")
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(File.active_objects.exists())
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.selected_file_ids, [])

    def test_a_document_without_text_is_refused(self, enqueue):
        response = self.attach(note(body=b"   \n"))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(File.active_objects.exists())

    def test_a_format_without_a_quick_text_reader_is_refused(self, enqueue):
        deck = note(
            "deck.pptx",
            b"PK\x03\x04",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )

        response = self.attach(deck)

        self.assertEqual(response.status_code, 400)
        self.assertIn("Upload it in Sources", response.data["error"])
        self.assertFalse(File.active_objects.exists())

    def test_another_users_chat_is_not_found(self, enqueue):
        stranger = User.objects.create_user(email="other@example.com", password="pw")
        theirs = Conversation.active_objects.create(user=stranger)

        response = self.attach(note(), conversation=theirs)

        self.assertEqual(response.status_code, 404)
        self.assertFalse(File.active_objects.exists())
