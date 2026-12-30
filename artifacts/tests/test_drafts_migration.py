"""A draft stays with its owner, also when the release is taken back."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    edit_by_hand,
    turn_into_drafts,
)
from conversations.constants import SenderType
from conversations.models import Conversation, Message


class DraftsMigrationTests(TransactionTestCase):
    """TransactionTestCase because migrations run outside the test transaction."""

    def tearDown(self):
        self.migrate_to_the_newest()

    def migrate_to_the_newest(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_there_and_back(self):
        user = get_user_model().objects.create_user(email="ranger@example.test")
        chat = Conversation.active_objects.create(user=user)
        reply = Message.active_objects.create(
            conversation=chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        drawn = create_artifact_sync(
            conversation=chat,
            message=reply,
            title="Trail Map",
            content="1",
            kind="visual",
            source_tool="make",
        )
        turn_into_drafts(reply)
        deleted = create_artifact_version_sync(drawn, content="2")
        deleted.soft_delete()
        drawn_anew = create_artifact_version_sync(drawn, content="3", message=reply)
        drawn.refresh_from_db()
        edit_by_hand(drawn, "4")

        state = MigrationExecutor(connection).migrate(
            [("artifacts", "0003_leaner_artifact")]
        )

        before = state.apps.get_model("artifacts", "Artifact")._base_manager
        self.assertEqual(
            dict(before.values_list("content", "message")),
            {"1": None, "2": None, "3": reply.id, "4": None},
        )

        self.migrate_to_the_newest()

        self.assertEqual(
            list(Artifact.active_objects.filter(message=reply)), [drawn_anew]
        )
        self.assertFalse(Artifact._base_manager.filter(is_draft=True).exists())
