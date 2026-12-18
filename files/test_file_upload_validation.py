from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from core.services.file_upload_service import FileUploadService
from files.constants import MAX_UPLOAD_SIZE


class FileUploadValidationTests(SimpleTestCase):
    def test_markdown_is_accepted_under_any_browser_mime_type(self):
        for content_type in (
            "text/markdown",
            "text/x-markdown",
            "application/octet-stream",
            "",
        ):
            uploaded = SimpleUploadedFile(
                "notes.md", b"# Notes", content_type=content_type
            )

            is_valid, error = FileUploadService.validate_file(uploaded, "notes.md")

            self.assertTrue(is_valid, content_type)
            self.assertIsNone(error)

    def test_a_file_without_an_extension_is_judged_by_mime_type(self):
        allowed = SimpleUploadedFile("report", b"x", content_type="application/pdf")
        rejected = SimpleUploadedFile(
            "archive.zip", b"x", content_type="application/zip"
        )

        self.assertEqual(
            FileUploadService.validate_file(allowed, "report"), (True, None)
        )
        self.assertEqual(
            FileUploadService.validate_file(rejected, "archive.zip"),
            (False, ".zip files are not supported"),
        )

    def test_legacy_office_formats_without_a_reader_are_refused(self):
        for name, content_type in (
            ("minutes.doc", "application/msword"),
            ("deck.ppt", "application/vnd.ms-powerpoint"),
        ):
            uploaded = SimpleUploadedFile(name, b"\xd0\xcf\x11\xe0", content_type)

            is_valid, _ = FileUploadService.validate_file(uploaded, name)

            self.assertFalse(is_valid, name)

    def test_an_unsupported_extension_is_not_let_in_by_its_mime_type(self):
        for name, content_type in (
            ("archive.zip", "application/pdf"),
            ("minutes.doc", "text/plain"),
        ):
            uploaded = SimpleUploadedFile(name, b"x", content_type)

            is_valid, _ = FileUploadService.validate_file(uploaded, name)

            self.assertFalse(is_valid, name)

    def test_media_is_accepted_by_extension_under_a_generic_mime_type(self):
        for name in ("memo.m4a", "clip.mov", "clip.avi", "memo.wma"):
            uploaded = SimpleUploadedFile(name, b"x", "application/octet-stream")

            self.assertEqual(
                FileUploadService.validate_file(uploaded, name), (True, None), name
            )

    def test_a_file_over_the_size_limit_is_refused(self):
        self.assertEqual(
            FileUploadService.validate_file_metadata(
                size=MAX_UPLOAD_SIZE + 1,
                file_name="scan.pdf",
                content_type="application/pdf",
            ),
            (False, "File is larger than 100 MB"),
        )
