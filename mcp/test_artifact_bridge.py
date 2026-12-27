"""Tests for the generic MCP-result to PDF-artifact bridge."""

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TransactionTestCase

from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import (
    create_artifact,
    create_artifact_version,
    turn_into_drafts,
)
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost
from mcp.services.artifact_bridge import (
    _detect_pdf_url,
    _extract_document_meta,
    _find_existing_artifact,
    _validate_artifact_url,
)


class DetectPdfUrlTests(SimpleTestCase):
    def test_structured_content_pdf(self):
        result = {
            "structuredContent": {
                "url": "http://quillmark-mcp:8080/artifacts/a.pdf",
                "mimeType": "application/pdf",
            }
        }
        self.assertEqual(
            _detect_pdf_url(result), "http://quillmark-mcp:8080/artifacts/a.pdf"
        )

    def test_resource_link_fallback(self):
        result = {
            "content": [
                {"type": "text", "text": "rendered"},
                {
                    "type": "resource_link",
                    "uri": "http://quillmark-mcp:8080/artifacts/b.pdf",
                    "mimeType": "application/pdf",
                },
            ]
        }
        self.assertEqual(
            _detect_pdf_url(result), "http://quillmark-mcp:8080/artifacts/b.pdf"
        )

    def test_non_pdf_and_malformed_results_are_ignored(self):
        self.assertIsNone(_detect_pdf_url(None))
        self.assertIsNone(_detect_pdf_url("plain text"))
        self.assertIsNone(_detect_pdf_url({"content": [{"type": "text"}]}))
        self.assertIsNone(
            _detect_pdf_url(
                {
                    "structuredContent": {
                        "url": "http://example.test/a.png",
                        "mimeType": "image/png",
                    }
                }
            )
        )


class ExistingDocumentTests(TransactionTestCase):
    async def test_documents_rendered_anew_are_their_next_versions(self):
        user = await get_user_model().objects.acreate(email="ranger@example.test")
        chat = await Conversation.active_objects.acreate(user=user)
        reply = await Message.active_objects.acreate(
            conversation=chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        host = ArtifactHost(message=reply, conversation=chat)
        rendered = {
            "message": reply,
            "title": "Trail memo",
            "content": "",
            "kind": ArtifactKind.PDF,
            "source_tool": "quillmark__create_document",
            "metadata": {"quill": "memo"},
        }

        async def render():
            earlier = await _find_existing_artifact(
                host, rendered["source_tool"], "memo", rendered["title"]
            )
            if earlier:
                return await create_artifact_version(earlier, **rendered)
            return await create_artifact(conversation=chat, **rendered)

        # Two documents of one answer are two, whatever they are called.
        first = {(await render()).group_id for _ in range(2)}
        self.assertEqual(len(first), 2)
        await sync_to_async(turn_into_drafts)(reply)
        anew = [await render() for _ in range(2)]
        self.assertEqual({memo.group_id for memo in anew}, first)
        self.assertEqual([memo.version for memo in anew], [2, 2])


class ArtifactUrlValidationTests(SimpleTestCase):
    def test_same_origin_is_allowed(self):
        _validate_artifact_url(
            "http://quillmark-mcp:8080/artifacts/a.pdf",
            "http://quillmark-mcp:8080/mcp",
        )

    def test_cross_origin_and_non_http_urls_are_rejected(self):
        with self.assertRaises(ValueError):
            _validate_artifact_url(
                "http://169.254.169.254/latest/meta-data",
                "http://quillmark-mcp:8080/mcp",
            )
        with self.assertRaises(ValueError):
            _validate_artifact_url(
                "file:///etc/passwd",
                "http://quillmark-mcp:8080/mcp",
            )


class ExtractDocumentMetaTests(SimpleTestCase):
    def test_subject_and_quill_are_extracted(self):
        content = (
            "~~~card-yaml\n$quill: cmu_memo@0.1.0\n$kind: main\n"
            "subject: FY27 Funding Request\n~~~\n\nBody."
        )
        meta = _extract_document_meta({"content": content})
        self.assertEqual(meta["quill"], "cmu_memo@0.1.0")
        self.assertEqual(meta["title"], "FY27 Funding Request")

    def test_headline_is_used_for_onepager(self):
        content = (
            "~~~card-yaml\n$quill: cmu_onepager@0.1.0\n$kind: main\n"
            "headline: DARE: The Case for FY27\n~~~\nBody"
        )
        self.assertEqual(
            _extract_document_meta({"content": content})["title"],
            "DARE: The Case for FY27",
        )

    def test_legacy_frontmatter_is_still_parsed(self):
        content = (
            "---\nQUILL: cmu_memo@0.1.0\n" "subject: FY27 Funding Request\n---\n\nBody."
        )
        meta = _extract_document_meta({"content": content})
        self.assertEqual(meta["quill"], "cmu_memo@0.1.0")
        self.assertEqual(meta["title"], "FY27 Funding Request")

    def test_fallback_title(self):
        meta = _extract_document_meta({"content": "no frontmatter here"})
        self.assertEqual(meta, {"quill": "", "title": "CMU Document"})
