"""Who sees what was made in a chat."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from artifacts.constants import ArtifactKind
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    edit_by_hand,
    turn_into_drafts,
)
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from notifications.models import Notification
from sharing.services.sharing_service import SharingService
from users.models import AccessCodeGroup


class SharedChatArtifactTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner, self.reader = (
            users.create_user(email=f"{name}@example.test", password="x")
            for name in ("owner", "reader")
        )
        self.chat = Conversation.active_objects.create(user=self.owner, title="Zion")
        self.url = f"/api/conversations/{self.chat.conversation_id}/artifacts/"
        self.reply = self.add_reply()
        self.visual = self.make("Visits", self.reply)

    def add_reply(self):
        return Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message="Here."
        )

    def make(self, title, reply):
        return create_artifact_sync(
            conversation=self.chat,
            message=reply,
            title=title,
            content=title,
            kind=ArtifactKind.VISUAL,
            source_tool="make",
        )

    def client_of(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def publish(self):
        Conversation.active_objects.update(is_published=True)

    def titles(self, client):
        return {row["title"] for row in client.get(self.url).json()}

    def test_whoever_may_read_the_chat_sees_what_its_replies_made(self):
        shares = {
            "published": self.publish,
            "shared with the reader": lambda: SharingService.share_item(
                "conversation",
                self.chat.conversation_id,
                [self.reader.email],
                self.owner,
            ),
            "shared with their group": self.share_with_group,
        }
        for name, share in shares.items():
            with self.subTest(name):
                Conversation.active_objects.update(is_published=False)
                self.reader.items_shared_with_me.all().delete()
                client = self.client_of(self.reader)
                self.assertEqual(client.get(self.url).status_code, 403)

                share()

                self.assertEqual(self.titles(client), {"Visits"})
                detail = client.get(f"{self.url}{self.visual.id}/")
                self.assertEqual(detail.json()["content"], "Visits")

    def share_with_group(self):
        group = AccessCodeGroup.objects.create(access_code="PARKS", max_capacity=5)
        for user in (self.owner, self.reader):
            user.access_code_group = group
            user.save()
        heard = Notification.objects.filter(user=self.reader)
        before = heard.count()
        with self.captureOnCommitCallbacks(execute=True):
            for _ in range(2):
                SharingService.share_with_access_code_group(
                    "conversation", self.chat.conversation_id, self.owner
                )
        # The rest of the group hears of it, once.
        self.assertEqual(heard.count(), before + 1)
        self.assertFalse(Notification.objects.filter(user=self.owner).exists())

    def test_someone_signed_out_sees_a_published_chat_and_no_other(self):
        signed_out = APIClient()
        messages = f"/api/conversations/{self.chat.conversation_id}/messages/"
        for url in (messages, self.url, f"{self.url}{self.visual.id}/"):
            with self.subTest(url=url):
                self.assertEqual(signed_out.get(url).status_code, 403)

        self.publish()

        self.assertEqual(self.titles(signed_out), {"Visits"})

    def test_what_no_reply_shows_any_more_is_the_owners_alone(self):
        deleted, block = self.add_reply(), self.make("Code block", None)
        page = self.make("Page of a deleted reply", deleted)
        deleted.soft_delete()
        self.publish()

        reader = self.client_of(self.reader)
        self.assertEqual(self.titles(reader), {"Visits"})
        for hidden in (block, page):
            answer = reader.get(f"{self.url}{hidden.id}/")
            self.assertEqual(answer.status_code, 404)
        self.assertEqual(
            self.titles(self.client_of(self.owner)),
            {"Visits", "Code block", "Page of a deleted reply"},
        )

    def test_a_reader_never_sees_a_draft(self):
        """Also not when its owner corrected it after the new answer had stood."""
        turn_into_drafts(self.reply)
        create_artifact_version_sync(self.visual, title="Anew", message=self.reply)
        self.visual.refresh_from_db()
        self.add_reply()
        by_hand = edit_by_hand(self.visual, "Corrected")
        self.publish()

        reader = self.client_of(self.reader)
        self.assertEqual(self.titles(reader), {"Anew"})
        for draft in (self.visual, by_hand):
            detail = reader.get(f"{self.url}{draft.id}/")
            self.assertEqual(detail.status_code, 404)
        for owner in (self.owner, self.reader):
            [copied] = self.chat.clone(user=owner).artifacts.all()
            self.assertEqual((copied.title, copied.is_draft), ("Anew", False))
        self.assertEqual(
            {
                (row["title"], row["version"], row["isDraft"], row["messageId"])
                for row in self.client_of(self.owner).get(self.url).json()
            },
            {
                ("Visits", 1, True, self.reply.id),
                ("Anew", 2, False, self.reply.id),
                ("Visits", 3, True, self.reply.id),
            },
        )

    def test_nobody_sees_a_version_of_a_kind_that_nothing_can_show(self):
        page = create_artifact_version_sync(self.visual, kind="page", title="Page")
        chart = self.make("Chart", self.reply)
        rows = Artifact._base_manager.filter(id__in=(self.visual.id, chart.id))
        rows.update(kind="chart")
        self.publish()

        for user in (self.owner, self.reader):
            client = self.client_of(user)
            self.assertEqual(self.titles(client), {"Page"})
            for hidden in (self.visual, chart):
                detail = client.get(f"{self.url}{hidden.id}/")
                self.assertEqual(detail.status_code, 404)
        [copied] = self.chat.clone(user=self.owner).artifacts.all()
        self.assertEqual(copied.title, "Page")
        after = create_artifact_version_sync(page, title="Page, corrected")
        self.assertEqual((after.version, after.group), (3, self.visual.group))
        self.assertEqual(rows.count(), 2)

    def test_a_visitor_changes_and_downloads_nothing(self):
        self.publish()
        block = {"messageId": self.reply.id, "language": "js", "content": "1"}
        artifact_url = f"/api/artifacts/{self.visual.id}/"
        for user, refusal in ((self.reader, 403), (None, 401)):
            client = self.client_of(user) if user else APIClient()
            with self.subTest(user=user):
                opened = client.post(self.url, block, format="json")
                edited = client.patch(
                    f"{artifact_url}content/", {"content": "2"}, format="json"
                )
                Artifact.active_objects.update(kind=ArtifactKind.PDF)
                file = client.get(f"{artifact_url}download/")
                self.assertEqual(
                    [each.status_code for each in (opened, edited, file)],
                    [404, refusal, refusal],
                )

    def test_a_visitor_of_a_public_bot_is_not_the_owner_of_their_chat(self):
        Conversation.active_objects.update(user=None, anonymous_session_id="visit-1")
        block = {"messageId": self.reply.id, "language": "js", "content": "1"}

        opened = APIClient().post(
            f"{self.url}?anonymous_session_id=visit-1", block, format="json"
        )

        self.assertEqual(opened.status_code, 404)

    def test_a_reader_gets_only_what_each_reply_made_last(self):
        corrected = create_artifact_version_sync(self.visual, title="Corrected")
        create_artifact_version_sync(
            self.visual, title="Changed later", message=self.add_reply()
        )
        self.publish()

        reader = self.client_of(self.reader)
        self.assertEqual(self.titles(reader), {"Corrected", "Changed later"})
        for version, status in ((self.visual, 404), (corrected, 200)):
            detail = reader.get(f"{self.url}{version.id}/")
            self.assertEqual(detail.status_code, status)
        self.assertEqual(
            self.titles(self.client_of(self.owner)),
            {"Visits", "Corrected", "Changed later"},
        )
