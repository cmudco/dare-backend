from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from files.models import File, Folder


@patch("core.services.file_upload_service.FileUploadService.enqueue_processing")
class UploadIntoFolderTests(APITestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(email="batch@example.test", password="x")
        self.other = users.create_user(email="batch-other@example.test", password="x")
        self.client.force_authenticate(self.user)

    def upload(self, **extra):
        data = {
            "files": SimpleUploadedFile("week-1.txt", b"Notes", "text/plain"),
            "names": "week-1.txt",
            "processing_mode": "basic",
            **extra,
        }
        response = self.client.post("/api/files/", data, format="multipart")
        for file in File.active_objects.filter(user=self.user):
            self.addCleanup(file.file.delete, save=False)
        return response

    def test_files_are_saved_into_the_users_folder(self, enqueue):
        folder = Folder.objects.create(name="Semester", user=self.user)

        response = self.upload(folder_id=folder.pk)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            list(folder.files.values_list("id", flat=True)), [response.data[0]["id"]]
        )

    def test_another_users_folder_is_not_found_and_nothing_is_saved(self, enqueue):
        theirs = Folder.objects.create(name="Theirs", user=self.other)

        response = self.upload(folder_id=theirs.pk)

        self.assertEqual(response.status_code, 404)
        self.assertFalse(File.active_objects.filter(user=self.user).exists())
        self.assertFalse(theirs.files.exists())
