"""What people made before the leaner artifact survives the way there and back."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from conversations.constants import SenderType
from conversations.models import Conversation, Message
from workflows.tests.test_step_artifacts import _make_run_step

OLD = "0001_initial"
ROWS_ONLY = "0002_rows_for_the_leaner_artifact"
NEW = "0003_leaner_artifact"


class LeanerArtifactMigrationTests(TransactionTestCase):
    """TransactionTestCase because migrations run outside the test transaction."""

    def setUp(self):
        self.migrate(OLD)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def migrate(self, name):
        """Migrate and use the models of that state."""
        apps = MigrationExecutor(connection).migrate([("artifacts", name)]).apps
        self.Artifact = apps.get_model("artifacts", "Artifact")
        self.Group = apps.get_model("artifacts", "ArtifactGroup")

    def make(self, group=None, **fields):
        fields = {"artifact_type": "code", "title": "Trail Map", **fields}
        return self.Artifact.active_objects.create(artifact_group=group, **fields)

    def make_group(self, **fields):
        return self.Group.active_objects.create(base_title="Trail Map", **fields)

    def make_chat(self, email):
        user = get_user_model().objects.create_user(email=email)
        return Conversation.active_objects.create(user=user)

    def make_reply(self, chat):
        return Message.active_objects.create(
            conversation=chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )

    def now(self, artifact):
        return self.Artifact.active_objects.get(id=artifact.id)

    def test_there_and_back(self):
        group = self.make_group()
        first = self.make(group, artifact_type="document", content="1")
        second = self.make(
            group, artifact_type="document", content="2", version=2, is_deleted=True
        )
        code = self.make(self.make_group(), metadata={"language": "python"})

        self.migrate(NEW)

        for old, content in ((first, "1"), (second, "2")):
            new = self.now(old)
            self.assertEqual((new.kind, new.content), ("markdown", content))
            self.assertEqual((new.group_id, new.language), (group.id, None))
        self.assertEqual(self.now(code).language, "python")
        word = self.Artifact.active_objects.create(
            group_id=group.id, kind="document", title="Memo", version=3
        )

        self.migrate(OLD)

        self.assertEqual(self.now(first).artifact_type, "document")
        self.assertEqual(self.now(word).artifact_type, "word")
        self.assertEqual(self.now(second).parent_artifact, self.now(first))
        self.assertEqual(
            {self.now(old).status for old in (first, second, code, word)}, {"completed"}
        )
        self.assertEqual(
            (self.now(first).filename, self.now(first).content_type),
            ("trail_map.md", "text/markdown"),
        )
        self.assertEqual(self.now(code).filename, "trail_map.py")

        self.migrate(NEW)

        self.assertEqual(self.now(first).kind, "markdown")
        self.assertEqual(self.now(word).kind, "document")

    def test_each_chat_gets_groups_of_its_own(self):
        ann, bob = self.make_chat("ann@example.test"), self.make_chat(
            "bob@example.test"
        )
        step = _make_run_step(ann.user)
        shared = self.make_group(conversation_id=ann.id)
        anns = self.make(
            shared,
            conversation_id=ann.id,
            message_id=self.make_reply(ann).id,
            content="Ann's",
        )
        bobs = self.make(shared, conversation_id=bob.id, content="Bob's", version=2)
        bobs_next = self.make(
            shared, conversation_id=bob.id, content="Bob's next", version=3
        )
        bobs_reply = self.make(
            shared,
            conversation_id=ann.id,
            message_id=self.make_reply(bob).id,
            content="Bob's reply",
            version=4,
        )
        shared.latest_version = bobs_reply
        shared.save()
        ungrouped = self.make(conversation_id=ann.id, content="Ann's first")
        copied = self.make(
            conversation_id=bob.id,
            content="Bob's copy",
            version=2,
            parent_artifact=ungrouped,
        )
        steps = self.make_group(workflow_run_step_id=step.id)
        in_run = self.make(steps, workflow_run_step_id=step.id, content="Run")
        from_run = self.make(
            steps,
            conversation_id=bob.id,
            workflow_run_step_id=step.id,
            content="Bob's from the run",
            version=2,
        )

        self.migrate(NEW)

        for old, chat, newest in (
            (anns, ann, anns),
            (bobs, bob, bobs_reply),
            (bobs_next, bob, bobs_reply),
            (bobs_reply, bob, bobs_reply),
            (ungrouped, ann, ungrouped),
            (copied, bob, copied),
            (from_run, bob, from_run),
        ):
            with self.subTest(content=old.content):
                new = self.now(old)
                self.assertEqual((new.content, new.version), (old.content, old.version))
                self.assertEqual(new.conversation_id, chat.id)
                self.assertEqual(new.group.conversation_id, chat.id)
                self.assertEqual(new.group.latest_version_id, newest.id)
                self.assertIsNone(new.workflow_run_step_id)
        self.assertEqual(self.now(anns).group_id, shared.id)
        self.assertEqual(self.now(in_run).group.latest_version_id, in_run.id)

        ann.delete()
        step.workflow_run.workflow.delete()
        left = self.Artifact.active_objects.values_list("content", flat=True)
        self.assertCountEqual(
            left,
            [
                "Bob's",
                "Bob's next",
                "Bob's reply",
                "Bob's copy",
                "Bob's from the run",
            ],
        )

    def test_versions_with_the_same_number_are_counted_again(self):
        group, tidy = self.make_group(), self.make_group()
        numbered = [self.make(group, version=number) for number in (1, 2, 3, 2)]
        kept = [self.make(tidy, version=number) for number in (2, 4)]
        deleted = self.make(tidy, version=5, is_deleted=True)
        self.Group.active_objects.filter(id=tidy.id).update(latest_version=deleted)

        self.migrate(NEW)

        self.assertEqual([self.now(old).version for old in numbered], [1, 2, 3, 4])
        self.assertEqual([self.now(old).version for old in kept], [2, 4])
        self.assertEqual(self.now(numbered[0]).group.latest_version_id, numbered[3].id)
        self.assertEqual(self.now(kept[0]).group.latest_version_id, kept[1].id)

    def test_going_back_keeps_columns_that_were_never_dropped(self):
        drawn = self.make(
            self.make_group(),
            filename="My Map.tsx",
            status="error",
            content_type="mine",
        )

        self.migrate(ROWS_ONLY)
        self.migrate(OLD)

        kept = self.now(drawn)
        self.assertEqual(
            (kept.filename, kept.status, kept.content_type),
            ("My Map.tsx", "error", "mine"),
        )
