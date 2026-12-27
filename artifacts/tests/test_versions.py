from threading import Barrier, Thread

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase

from artifacts.constants import ArtifactKind
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    turn_into_drafts,
)
from conversations.constants import SenderType
from conversations.models import Conversation, Message


def make_artifact(**fields):
    user = get_user_model().objects.create_user(email="ranger@example.test")
    chat = Conversation.active_objects.create(user=user)
    reply = Message.active_objects.create(
        conversation=chat, sender_type=SenderType.AI_ASSISTANT, message=""
    )
    return create_artifact_sync(
        conversation=chat,
        message=reply,
        title="Trail",
        content="Mist",
        kind=ArtifactKind.CODE,
        source_tool="code_block",
        **fields,
    )


class NewVersionTests(TestCase):
    def test_a_version_is_a_copy_of_the_newest_with_the_changes(self):
        first = make_artifact(language="python", metadata={"source_hash": "1"})
        Artifact.active_objects.filter(id=first.id).update(position=40)
        create_artifact_version_sync(first, title="Falls")

        third = create_artifact_version_sync(first, content="Upper Yosemite Fall")

        third.refresh_from_db()
        self.assertEqual((third.version, third.group), (3, first.group))
        self.assertEqual((third.title, third.content), ("Falls", "Upper Yosemite Fall"))
        self.assertEqual((third.kind, third.language), ("code", "python"))
        self.assertEqual(third.metadata, {"source_hash": "1"})
        self.assertEqual(third.conversation, first.conversation)
        self.assertEqual((third.message, third.position), (first.message, 40))
        self.assertEqual(third.source_tool, "")
        self.assertEqual(third.group.latest_version, third)

    def test_an_answer_written_anew_starts_from_what_came_before_it(self):
        first = make_artifact()
        again = Message.active_objects.create(
            conversation=first.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="",
        )
        second = create_artifact_version_sync(first, content="Mist 2", message=again)

        turn_into_drafts(again)

        second.refresh_from_db()
        self.assertEqual((second.message, second.is_draft), (again, True))
        third = create_artifact_version_sync(second, title="Falls", message=again)
        self.assertEqual((third.version, third.content), (3, "Mist"))
        self.assertFalse(third.is_draft)
        self.assertEqual(third.group.latest_version, third)

    def test_a_thing_without_any_reply_left_keeps_its_newest_version(self):
        first = make_artifact()
        create_artifact_version_sync(first, content="Vernal Fall")

        turn_into_drafts(first.message)

        third = create_artifact_version_sync(
            first, title="Falls", message=first.message
        )
        self.assertEqual((third.version, third.content), (3, "Vernal Fall"))
        self.assertFalse(third.is_draft)


class VersionsAtOnceTests(TransactionTestCase):
    def test_versions_saved_at_once_get_numbers_of_their_own(self):
        artifact = make_artifact()
        together = Barrier(4)

        def save():
            together.wait()
            create_artifact_version_sync(artifact, content="Vernal Fall")
            connection.close()

        threads = [Thread(target=save) for _ in range(together.parties)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        versions = artifact.group.versions.values_list("version", flat=True)
        self.assertEqual(sorted(versions), [1, 2, 3, 4, 5])
