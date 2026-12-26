"""What a user is told about the files they added, and when."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from files.constants import FileStatus
from files.models import File
from files.services.file_news import announce_file_results
from files.tasks import refresh_file_embeddings
from notifications.constants import NotificationCategory
from notifications.models import Notification
from users.constants import AuthSourceChoice


class FileNewsTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="file-news@example.com", password="x"
        )
        self.client.force_authenticate(self.user)

    def file(self, name, status=FileStatus.PROCESSED, awaited=True, **fields):
        return File.active_objects.create(
            user=self.user,
            name=name,
            status=status,
            owner_awaits_result=awaited,
            **fields,
        )

    def news(self):
        return list(
            Notification.objects.order_by("pk").values_list("title", "category")
        )

    def test_files_added_together_are_reported_together_after_the_last_one(self):
        self.file("a.pdf")
        self.file("b.pdf", FileStatus.NEEDS_OCR)
        last = self.file("c.pdf", FileStatus.PROCESSING)
        announce_file_results(self.user.pk)
        self.assertEqual(self.news(), [])

        File.active_objects.filter(pk=last.pk).update(status=FileStatus.PROCESSED)
        announce_file_results(self.user.pk)
        announce_file_results(self.user.pk)
        self.assertEqual(
            self.news(), [("1 of 3 files aren't ready", NotificationCategory.WARNING)]
        )

    def test_a_kept_earlier_version_is_a_problem_too(self):
        self.file("a.pdf", error_message="Reprocessing failed; the previous was kept.")
        announce_file_results(self.user.pk)
        self.assertEqual(
            self.news(), [("“a.pdf” isn't ready", NotificationCategory.WARNING)]
        )

    def upload(self, name):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/files/",
                {"files": [SimpleUploadedFile(name, b"x")], "names": [name]},
            )
        self.assertEqual(response.status_code, 201)

    def test_a_refused_upload_is_reported_at_once_but_only_to_dare_users(self):
        with patch(
            "files.api.views.detect_platform_from_request",
            return_value=AuthSourceChoice.SOCRATIC_BOTS,
        ):
            self.upload("lesson.doc")
        self.assertEqual(self.news(), [])
        self.upload("reed.doc")
        self.assertEqual(
            self.news(), [("“reed.doc” isn't ready", NotificationCategory.WARNING)]
        )

    @patch("files.tasks.DocumentIngestionService.process")
    def test_rebuilding_an_index_for_the_server_is_not_news(self, process):
        file = self.file("a.pdf", awaited=False)
        refresh_file_embeddings(file.pk, self.user.pk)
        process.assert_called_once()
        self.assertEqual(self.news(), [])
