"""A document waiting for a worker says so, instead of claiming to be analyzed."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from core.services.document_ingestion_service import (
    DocumentIngestionCommand,
    DocumentIngestionService,
)
from files.constants import DocumentOcrStatus, FileStatus
from files.models import DocumentOcrRequest, File


class WorkerStopped(Exception):
    pass


class QueuedStageTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="queued@example.test", password="x"
        )
        self.client.force_authenticate(self.user)

    def shown_stage(self, file_id):
        with patch("files.api.views.get_queue") as queue:
            queue.return_value.fetch_job.return_value = None
            response = self.client.post(
                "/api/files/job-statuses/", {"fileIds": [file_id]}, format="json"
            )
        return response.data[0]["processingStage"]

    @patch("core.services.file_upload_service.FileUploadService.enqueue_processing")
    def test_an_upload_waits_until_a_worker_starts_it(self, enqueue):
        response = self.client.post(
            "/api/files/",
            {
                "files": SimpleUploadedFile("notes.txt", b"Notes", "text/plain"),
                "names": "notes.txt",
                "processing_mode": "basic",
            },
            format="multipart",
        )
        file = File.active_objects.get(pk=response.data[0]["id"])
        self.addCleanup(file.file.delete, save=False)
        self.assertEqual(self.shown_stage(file.pk), "queued")

        seen = []

        def stop_after_recording_the_stage():
            seen.append(self.shown_stage(file.pk))
            raise WorkerStopped

        with patch(
            "core.services.document_ingestion_service.DocumentProcessor",
            side_effect=stop_after_recording_the_stage,
        ), self.assertRaises(WorkerStopped):
            DocumentIngestionService().process(
                DocumentIngestionCommand.from_raw(file.pk)
            )
        self.assertEqual(seen, ["parsing"])

    @patch("files.services.document_reprocessing_service.enqueue")
    def test_reprocessing_waits_in_line_again(self, enqueue):
        file = File.active_objects.create(
            user=self.user,
            name="notes.txt",
            file="files/notes.txt",
            status=FileStatus.PROCESSED,
            processing_stage="complete",
        )
        self.client.post(
            f"/api/files/{file.pk}/reprocess/",
            {"action": "reparse", "processingMode": "basic"},
            format="json",
        )
        self.assertEqual(self.shown_stage(file.pk), "queued")

    @patch("files.services.document_ocr_approval_service.enqueue")
    def test_an_approved_scan_waits_in_line_again(self, enqueue):
        enqueue.return_value.id = "ocr-job"
        file = File.active_objects.create(
            user=self.user,
            name="scan.pdf",
            file="files/scan.pdf",
            status=FileStatus.NEEDS_OCR,
            processing_stage="complete",
        )
        DocumentOcrRequest.objects.create(
            file=file,
            status=DocumentOcrStatus.AWAITING_APPROVAL,
            detected_pages=20,
            page_limit=10,
            max_page_limit=100,
        )
        self.client.post(
            f"/api/files/{file.pk}/approve-ocr/", {"pageLimit": 10}, format="json"
        )
        self.assertEqual(self.shown_stage(file.pk), "queued")
