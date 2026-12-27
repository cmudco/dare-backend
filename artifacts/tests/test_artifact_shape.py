"""An artifact looks the same wherever the browser meets it."""

import base64

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from artifacts.constants import ArtifactKind
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    turn_into_drafts,
    with_listed_content,
)
from artifacts.services.events import send_artifact
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost

PDF = b"%PDF-1.4 Yosemite"


class ArtifactShapeTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="ranger@example.test", password="x"
        )
        self.chat = Conversation.active_objects.create(user=self.user)
        self.reply = Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f"/api/conversations/{self.chat.conversation_id}/artifacts/"

    def make(self, kind, content, title="Park visits"):
        return create_artifact_sync(
            conversation=self.chat,
            message=self.reply,
            title=title,
            content=content,
            kind=kind,
            source_tool="a_tool",
        )

    def make_pdf(self):
        encoded = base64.b64encode(PDF).decode()
        return self.make(ArtifactKind.PDF, f"data:application/pdf;base64,{encoded}")

    def listed(self):
        return self.client.get(self.url).json()

    def sent(self, artifact):
        """The event about a new version, without what only events have."""
        events = []

        async def send(event):
            events.append(event)

        host = ArtifactHost(message=self.reply, conversation=self.chat)
        async_to_sync(send_artifact)(artifact, host, send)
        [event] = events
        self.assertEqual(event.pop("type"), "artifact_saved")
        return event

    def test_list_detail_and_event_agree(self):
        artifact = self.make(ArtifactKind.CHART, '{"type": "bar"}')

        detail = self.client.get(f"{self.url}{artifact.id}/").json()

        self.assertEqual(
            detail,
            {
                "id": artifact.id,
                "groupId": artifact.group_id,
                "kind": "chart",
                "title": "Park visits",
                "version": 1,
                "createdAt": detail["createdAt"],
                "content": '{"type": "bar"}',
                "language": None,
                "messageId": self.reply.id,
                "isDraft": False,
                "position": None,
                "conversationId": self.chat.conversation_id,
            },
        )
        self.assertEqual(self.listed(), [detail])
        self.assertEqual(self.sent(artifact), detail)

    def test_only_the_detail_view_carries_a_pdf(self):
        artifact = self.make_pdf()

        detail = self.client.get(f"{self.url}{artifact.id}/").json()

        self.assertEqual(detail["content"], artifact.content)
        light = {**detail, "content": None}
        self.assertEqual(self.listed(), [light])
        self.assertEqual(self.sent(artifact), light)

    def test_lists_carry_the_content_of_the_newest_version_only(self):
        first = self.make(ArtifactKind.CHART, "one")
        second = create_artifact_version_sync(first, content="two")

        carried = {row["id"]: row["content"] for row in self.listed()}
        self.assertEqual(carried, {second.id: "two", first.id: None})
        self.assertEqual(self.sent(second)["content"], "two")
        older = self.client.get(f"{self.url}{first.id}/").json()
        self.assertEqual(older["content"], "one")

    def test_a_list_loads_only_what_it_sends(self):
        first = self.make(ArtifactKind.CHART, "one")
        second = create_artifact_version_sync(first, content="two")
        pdf = self.make_pdf()

        versions = with_listed_content(self.chat.artifacts.all())

        self.assertEqual(
            {version.id for version in versions if version.get_deferred_fields()},
            {first.id, pdf.id},
        )
        self.assertIn(second, versions)

    def test_a_version_saved_by_hand_has_plain_line_endings(self):
        page = self.make(ArtifactKind.PAGE, "<h1>Zion</h1>\n<p>Up</p>")

        self.client.patch(
            f"/api/artifacts/{page.id}/content/",
            {"content": "<h1>Zion</h1>\r\n<p>Down</p>"},
            format="json",
        )

        self.assertEqual(self.listed()[0]["content"], "<h1>Zion</h1>\n<p>Down</p>")

    def edit(self, version, content):
        """Save an edit by hand and return the version that it made."""
        answer = self.client.patch(
            f"/api/artifacts/{version.id}/content/", {"content": content}, format="json"
        )
        return Artifact.active_objects.get(id=answer.json()["id"])

    def test_an_edit_by_hand_corrects_the_version_that_was_open(self):
        visual = self.make(ArtifactKind.VISUAL, "bars()")
        Artifact.active_objects.update(position=4)
        again = self.reply_again()
        create_artifact_version_sync(
            visual, kind="page", title="Explorer", content="<h1/>", message=again
        )

        edited = self.edit(visual, "bars(1)")

        self.assertEqual((edited.version, edited.content), (3, "bars(1)"))
        self.assertEqual((edited.kind, edited.title), ("visual", "Park visits"))
        self.assertEqual((edited.message, edited.position), (self.reply, 4))
        self.assertTrue(edited.is_newest)

    def test_an_edited_draft_stays_a_draft(self):
        first = self.make(ArtifactKind.VISUAL, "bars()")
        again = self.reply_again()
        draft = create_artifact_version_sync(
            first, title="Second try", content="lines()", message=again
        )
        turn_into_drafts(again)
        self.reply_again()

        edited = self.edit(draft, "lines(1)")

        self.assertEqual((edited.version, edited.content), (3, "lines(1)"))
        self.assertEqual(edited.title, "Second try")
        self.assertEqual((edited.message, edited.is_draft), (again, True))
        drafts = {
            row["version"]: row["messageId"] for row in self.listed() if row["isDraft"]
        }
        self.assertEqual(drafts, {2: again.id, 3: again.id})

    def reply_again(self):
        return Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )

    def test_downloads_are_named_after_the_title_and_typed_by_the_format(self):
        slides = self.make(ArtifactKind.PPTX, '{"title": "Parks", "slides": []}')
        powerpoint = (
            "application/vnd.openxmlformats-officedocument"
            ".presentationml.presentation"
        )
        for artifact, query, name, mime_type, start in (
            (slides, "", "park_visits.pptx", powerpoint, b"PK"),
            (slides, "?format=pdf", "park_visits.pdf", "application/pdf", b"%PDF"),
            (self.make_pdf(), "", "park_visits.pdf", "application/pdf", PDF),
        ):
            with self.subTest(kind=artifact.kind, query=query):
                file = self.client.get(f"/api/artifacts/{artifact.id}/download/{query}")
                self.assertEqual(file["Content-Type"], mime_type)
                self.assertIn(f'filename="{name}"', file["Content-Disposition"])
                self.assertTrue(file.content.startswith(start))

    def test_a_kind_without_that_format_is_refused(self):
        chart = self.make(ArtifactKind.CHART, "{}")
        for query, wanted in (("", "pdf"), ("?format=pptx", "pptx")):
            answer = self.client.get(f"/api/artifacts/{chart.id}/download/{query}")
            self.assertEqual(answer.status_code, 400)
            self.assertEqual(
                answer.json()["error"], f"{wanted} download is not supported for chart"
            )
