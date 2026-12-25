import shutil
import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

TEST_MEDIA_ROOT = tempfile.mkdtemp()


def image_bytes(image_format):
    output = BytesIO()
    frame = Image.new("RGB", (4, 4), "green")
    extra = (
        {"save_all": True, "append_images": [frame]} if image_format == "MPO" else {}
    )
    frame.save(output, image_format, **extra)
    return output.getvalue()


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class AvatarUploadTests(APITestCase):
    """The stored avatar's type comes from its bytes, not from what the upload says."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(shutil.rmtree, TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="ranger@example.com", password="x"
        )
        self.client.force_authenticate(self.user)

    def upload(self, name, data, content_type):
        return self.client.post(
            "/users/api/avatar/upload/",
            {"avatar": SimpleUploadedFile(name, data, content_type)},
            format="multipart",
        )

    def test_the_extension_matches_the_image(self):
        for image_format, extension in (
            ("JPEG", ".jpg"),
            ("MPO", ".jpg"),
            ("PNG", ".png"),
            ("GIF", ".gif"),
            ("WEBP", ".webp"),
        ):
            response = self.upload("photo.html", image_bytes(image_format), "image/png")

            self.assertEqual(response.status_code, 200)
            self.user.refresh_from_db()
            self.assertTrue(self.user.avatar_url.endswith(extension))

    def test_a_file_that_is_not_an_image_is_refused(self):
        response = self.upload("photo.png", b"<h1>Yosemite</h1>", "image/png")

        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar_url)
