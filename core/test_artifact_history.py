"""The model sees editable text and file metadata, never a binary download."""

import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

from django.test import SimpleTestCase

from conversations.api.views import _build_artifact_download_response
from conversations.constants import ArtifactType
from conversations.models import Artifact, Conversation
from core.services.llm_helpers import history_helpers
from dare_tools.services.result_formatters import format_dare_result_for_llm
from users.models import User


class ArtifactHistoryTests(SimpleTestCase):
    def artifact(self, kind: ArtifactType, content: str) -> Artifact:
        return Artifact(
            id=7,
            title="Workshop",
            artifact_group_id=4,
            version=2,
            artifact_type=kind,
            content=content,
        )

    def test_binary_download_keeps_only_metadata_in_model_history(self):
        for kind, mime in (
            (ArtifactType.PDF, "application/pdf"),
            (ArtifactType.PPTX, "application/vnd.dare.pptx+json"),
            (
                ArtifactType.PPTX,
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ):
            with self.subTest(kind=kind):
                data_url = f"data:{mime};base64," + "QUJD" * 4000
                artifact = self.artifact(kind, data_url)
                history = history_helpers._format_artifact_for_history(artifact)
                self.assertIn("[Artifact #7] Workshop", history)
                self.assertIn(f"Type: {kind} | Version: v2 | Group: 4", history)
                self.assertNotIn("data:", history)
                self.assertNotIn("QUJD", history)
                self.assertEqual(artifact.content, data_url)

    def test_follow_up_after_pdf_keeps_editable_slide_json_and_group_identity(self):
        pdf = self.artifact(ArtifactType.PDF, "data:application/pdf;base64,QUJD")
        slides = self.artifact(ArtifactType.PPTX, '{"slides": [{"title": "Room"}]}')
        old = SimpleNamespace(
            id=6, artifact_group=SimpleNamespace(id=4, latest_version=slides)
        )
        memo = SimpleNamespace(
            id=5, artifact_group=SimpleNamespace(id=3, latest_version=pdf)
        )
        pdf.artifact_group_id = 3
        msg = SimpleNamespace(id=1, artifacts=Mock())
        msg.artifacts.filter.return_value = [memo, old, old]

        history = history_helpers._append_artifact_context(
            msg, "Your files are ready.", set()
        )

        self.assertIn("Your files are ready.", history)
        self.assertEqual(history.count(slides.content), 1)
        self.assertNotIn("base64", history)
        self.assertIn("Group: 3", history)

    def test_history_formatting_preserves_both_download_formats(self):
        owner = User(id=1)
        host = Conversation(id=5, user=owner)
        request = SimpleNamespace(user=owner, query_params={})
        memo = self.artifact(ArtifactType.PDF, "data:application/pdf;base64,JVBERi0=")
        memo.conversation = host
        history_helpers._format_artifact_for_history(memo)
        response = _build_artifact_download_response(request, memo, memo.id)
        self.assertEqual(response.content, b"%PDF-")

        slides = {"slides": [{"title": "Room 204"}, {"title": "24 sheets"}]}
        deck = self.artifact(ArtifactType.PPTX, json.dumps(slides))
        deck.conversation = host
        history_helpers._format_artifact_for_history(deck)
        response = _build_artifact_download_response(request, deck, deck.id)
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIn(b"Room 204", archive.read("ppt/slides/slide1.xml"))
            self.assertIn(b"24 sheets", archive.read("ppt/slides/slide2.xml"))

    def test_existing_echo_is_omitted_from_replay_only(self):
        msg = SimpleNamespace(id=1, artifacts=Mock())
        msg.artifacts.filter.return_value = []
        echo = (
            "Ready. [Artifact #2] Slides --- Content --- "
            "data:application/vnd.openxmlformats-officedocument.presentationml.presentation;"
            "base64,QUJDRA=="
        )
        history = history_helpers._append_artifact_context(msg, echo, set())
        self.assertTrue(history.startswith("Ready."))
        self.assertNotIn("QUJD", history)
        self.assertIn("base64,QUJDRA==", echo)

    def test_slide_result_gives_a_short_confirmation_without_file_bytes(self):
        config = {
            "title": "Workshop",
            "slides": [{"title": "Room"}, {"title": "Sheets"}],
        }
        result = {"success": True, "artifact_id": 7, "ppt_config": config}
        text = format_dare_result_for_llm("create_pptx", result)
        self.assertIn("Artifact ID: 7", text)
        self.assertIn("Slides: 2", text)
        self.assertIn("artifact panel", text)
        self.assertNotIn("Sheets", text)
        self.assertEqual(result["ppt_config"], config)
