import base64
import shutil
import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from core.services.file_upload_service import FileUploadService
from files.constants import FileStatus

TEST_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class RefusedUploadTests(TestCase):
    """A refused upload leaves its reason behind, never its bytes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(shutil.rmtree, TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="ranger@example.com", password="x"
        )

    def save_chat_image(self, data, name="trail.html", mime_type="image/png"):
        return FileUploadService.save_base64_image(
            base64_data=f"data:{mime_type};base64,{base64.b64encode(data).decode()}",
            filename=name,
            mime_type=mime_type,
            user=self.user,
        )

    def test_an_unsupported_file_is_recorded_but_not_stored(self):
        upload = SimpleUploadedFile("page.html", b"<h1>Trail</h1>", "text/html")

        file = FileUploadService.create_file_instance(upload, "page.html", self.user)

        self.assertEqual(file.status, FileStatus.FAILED)
        self.assertEqual(file.error_message, ".html files are not supported")
        self.assertFalse(file.file)

    def test_a_chat_image_is_named_after_its_real_type(self):
        output = BytesIO()
        Image.new("RGB", (4, 4), "green").save(output, "PNG")

        file = self.save_chat_image(output.getvalue())

        self.assertEqual(file.name, "trail.png")
        self.assertTrue(file.file.name.endswith(".png"))

    def test_a_chat_image_that_is_not_an_image_is_not_stored(self):
        self.assertIsNone(self.save_chat_image(b"<h1>Trail</h1>"))
