"""An artifact looks the same wherever the browser meets it."""

import base64
import json

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
)
from artifacts.services.events import send_artifact
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from conversations.services.message_coordinator import MessageCoordinator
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
        async_to_sync(send_artifact)("artifact_created", artifact, host, send)
        [event] = events
        self.assertEqual(event.pop("type"), "artifact_created")
        return event

    def history(self):
        """The artifacts a chat gets when its socket opens."""
        payloads = []

        async def send(payload):
            payloads.append(json.loads(payload))

        coordinator = MessageCoordinator(
            conversation=self.chat, user=self.user, platform="DARE", send_callback=send
        )
        async_to_sync(coordinator.send_conversation_history)()
        return payloads[0]["artifacts"]

    def test_list_detail_event_and_history_agree(self):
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
                "position": None,
                "conversationId": self.chat.conversation_id,
            },
        )
        self.assertEqual(self.listed(), [detail])
        self.assertEqual(self.sent(artifact), detail)
        self.assertEqual(self.history(), [detail])

    def test_only_the_detail_view_carries_a_pdf(self):
        artifact = self.make_pdf()

        detail = self.client.get(f"{self.url}{artifact.id}/").json()

        self.assertEqual(detail["content"], artifact.content)
        light = {**detail, "content": None}
        self.assertEqual(self.listed(), [light])
        self.assertEqual(self.sent(artifact), light)
        self.assertEqual(self.history(), [light])

    def test_lists_carry_the_content_of_the_newest_version_only(self):
        first = self.make(ArtifactKind.CHART, "one")
        second = create_artifact_version_sync(first, content="two")

        carried = {second.id: "two", first.id: None}
        for rows in (self.listed(), self.history()):
            self.assertEqual({row["id"]: row["content"] for row in rows}, carried)
        self.assertEqual(self.sent(second)["content"], "two")
        older = self.client.get(f"{self.url}{first.id}/").json()
        self.assertEqual(older["content"], "one")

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
