import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from files.models import File, Tag


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class FileEditTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(email="owner@example.test")
        self.client = APIClient()
        self.client.force_authenticate(user)
        self.tag = Tag.objects.create(user=user, label="Parks")
        self.file = File.active_objects.create(
            user=user,
            name="guide.pdf",
            file="files/guide.pdf",
            file_type="application/pdf",
        )
        self.url = f"/api/files/{self.file.pk}/"

    def test_an_edit_cannot_replace_what_was_uploaded(self):
        for method in (self.client.patch, self.client.put):
            page = SimpleUploadedFile("page.html", b"<script></script>", "text/html")
            response = method(
                self.url, {"file": page, "file_type": "text/html"}, format="multipart"
            )
            self.assertEqual(response.status_code, 200)
            self.file.refresh_from_db()
            self.assertEqual(
                (self.file.file.name, self.file.file_type),
                ("files/guide.pdf", "application/pdf"),
            )

    def test_a_file_can_be_renamed_and_tagged(self):
        response = self.client.patch(
            self.url, {"name": "Yosemite.pdf", "tags": [self.tag.pk]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "Yosemite.pdf")
        self.assertEqual(response.data["tags"], [self.tag.pk])
