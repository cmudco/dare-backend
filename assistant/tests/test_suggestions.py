"""Suggestions: what is raised, for whom, and what the user's answer does."""

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from assistant.constants import (
    HEAVY_PROMPT_TOKENS,
    LIST_SUGGESTIONS,
    LONG_CHAT_MESSAGES,
    NEW_ACCOUNT_CHATS,
    REPEATED_SETUP_CHATS,
    SUGGESTION_REST_DAYS,
    UNSORTED_FILES,
    ProposalStatus,
    SuggestionKind,
)
from assistant.models import (
    AssistantMessage,
    AssistantProposal,
    AssistantSuggestionAnswer,
)
from assistant.services.account_tools import execute_account_tool
from assistant.services.proposal_service import apply_actions, undo_actions
from assistant.tests.test_assistant import AssistantTestCase
from billing.models import Wallet
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from feature_flags.constants import ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.models import FeatureFlag
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from notifications.constants import NotificationCategory
from notifications.services import notify
from projects.models import PersonalProject
from users.constants import ProactiveHelp
from workflows.constants import WorkflowRunStepStatus
from workflows.models import Workflow, WorkflowRun

URL = "/api/assistant/suggestions/"


class SuggestionTestCase(AssistantTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)
        Wallet.objects.update_or_create(
            user=self.user, defaults={"balance": Decimal("10")}
        )
        for key in (ENABLE_RAG, ENABLE_RESEARCH):
            FeatureFlag.objects.update_or_create(
                key=key, defaults={"default_enabled": True}
            )

    def shown(self, path, user=None):
        self.client.force_authenticate(user or self.user)
        response = self.client.get(URL, {"path": path})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def kinds(self, path, user=None):
        return [item["kind"] for item in self.shown(path, user)]

    def standing_out(self):
        """What Ask DARE finds when it looks through the whole account."""
        found = execute_account_tool(LIST_SUGGESTIONS, {}, self.user)
        return [item["title"] for item in found["suggestions"]]

    def test_what_waits_for_the_user_comes_first(self):
        notify(
            self.user.pk,
            title="OK to use Web Search?",
            message="It waits.",
            category=NotificationCategory.INFO,
            path="/conversation/A",
            action_label="Review it",
        )
        notify(
            self.user.pk,
            title="Your graph is ready",
            message="",
            category=NotificationCategory.SUCCESS,
        )
        found = execute_account_tool(LIST_SUGGESTIONS, {}, self.user)
        self.assertEqual(
            found["waiting_for_the_user"],
            [
                {
                    "title": "OK to use Web Search?",
                    "detail": "It waits.",
                    "page": "/conversation/A",
                }
            ],
        )

    def outdated_graph(self, name="Pensions"):
        graph = KnowledgeGraph.objects.create(
            user=self.user, name=name, status=GraphStatus.READY
        )
        graph.unread_files.add(self.file(f"{name}.md"))
        return graph

    def answer(self, suggestion, answer):
        response = self.client.post(
            f"{URL}answer/",
            {
                "kind": suggestion["kind"],
                "subject": suggestion["subject"],
                "answer": answer,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 204)

    def prepare(self, suggestion, path):
        return self.client.post(
            f"{URL}prepare/",
            {
                "kind": suggestion["kind"],
                "subject": suggestion["subject"],
                "path": path,
            },
            format="json",
        )

    def file(self, name="Paul_Barnwell.md", **fields):
        fields.setdefault("status", FileStatus.PROCESSED)
        return File.active_objects.create(user=self.user, name=name, **fields)

    def chat(self, **fields):
        return Conversation.active_objects.create(user=self.user, **fields)

    def reading_chat(self, tokens=HEAVY_PROMPT_TOKENS, replies=2, **document):
        source = self.file(token_counts={"o200k": tokens}, **document)
        chat = self.chat(selected_file_ids=[source.id])
        self.reply(chat, times=replies)
        return chat, f"/conversation/{chat.conversation_id}"

    def reply(self, chat, times=1, tokens=100):
        for _ in range(times):
            Message.active_objects.create(
                conversation=chat,
                sender_type=SenderType.AI_ASSISTANT,
                usage_details=[{"input_tokens": tokens}, {"input_tokens": 90_000}],
            )


class SuggestionRuleTests(SuggestionTestCase):
    def test_only_a_heavy_chat_that_reads_in_full_is_told_to_search(self):
        _, heavy = self.reading_chat()
        self.assertEqual(self.kinds(heavy), [SuggestionKind.HEAVY_SOURCES])
        for light in (
            self.reading_chat(tokens=HEAVY_PROMPT_TOKENS - 1)[1],
            self.reading_chat(replies=1)[1],
            # Without an index there is nothing to switch to.
            self.reading_chat(status=FileStatus.STORED)[1],
        ):
            self.assertEqual(self.kinds(light), [])

    def test_a_long_chat_is_raised_only_when_its_history_is_the_cost(self):
        chat = self.chat()
        path = f"/conversation/{chat.conversation_id}"
        self.reply(chat, times=LONG_CHAT_MESSAGES, tokens=HEAVY_PROMPT_TOKENS)
        self.assertEqual(self.kinds(path), [SuggestionKind.LONG_CHAT])
        chat.selected_embedding_ids = [self.file().id]
        chat.save(update_fields=["selected_embedding_ids"])
        self.assertEqual(self.kinds(path), [])

    def test_a_graph_is_offered_only_when_it_covers_every_document(self):
        covered, extra = self.file("a.md"), self.file("b.md")
        graph = KnowledgeGraph.objects.create(
            user=self.user, name="Pensions", status=GraphStatus.READY
        )
        graph.files.add(covered)
        chat = self.chat(selected_embedding_ids=[covered.id])
        path = f"/conversation/{chat.conversation_id}"
        self.assertEqual(self.kinds(path), [SuggestionKind.GRAPH_FITS_CHAT])
        chat.selected_embedding_ids = [covered.id, extra.id]
        chat.save(update_fields=["selected_embedding_ids"])
        self.assertEqual(self.kinds(path), [])

    def test_a_graph_is_not_told_to_open_the_page_it_is_on(self):
        self.chats_of_an_established_account()
        graph = self.outdated_graph()
        self.assertEqual(
            self.kinds("/knowledge-graphs"), [SuggestionKind.GRAPH_OUTDATED]
        )
        self.assertEqual(self.kinds(f"/knowledge-graphs/{graph.id}"), [])

    def test_a_failure_is_left_to_its_notification(self):
        self.chats_of_an_established_account()
        self.file(status=FileStatus.FAILED)
        self.assertEqual(self.kinds("/files"), [])
        self.assertIn("1 file couldn't be processed", self.standing_out())

    def test_the_tool_leaves_out_what_is_old_or_settled(self):
        failed = self.file(status=FileStatus.FAILED)
        File._base_manager.filter(pk=failed.pk).update(
            updated_at=timezone.now() - timedelta(days=30)
        )
        workflow = Workflow.objects.create(user=self.user)
        run = {"workflow": workflow, "user": self.user}
        WorkflowRun.objects.create(status=WorkflowRunStepStatus.FAILED, **run)
        self.assertEqual(self.standing_out(), [f"“{workflow.title}” didn't finish"])
        WorkflowRun.objects.create(status=WorkflowRunStepStatus.COMPLETED, **run)
        self.assertEqual(self.standing_out(), [])

    def test_the_tool_tells_of_a_low_wallet_before_it_is_empty(self):
        Wallet.objects.filter(user=self.user).update(balance=Decimal("0.40"))
        self.assertEqual(self.standing_out(), ["Your wallet is down to $0.40"])

    def chats_of_an_established_account(self):
        for _ in range(NEW_ACCOUNT_CHATS):
            self.chat()


class SuggestionAnswerTests(SuggestionTestCase):
    def test_dismissing_hides_one_occurrence_and_not_the_next(self):
        graph = self.outdated_graph()
        self.answer(self.shown("/knowledge-graphs")[0], "dismissed")
        self.assertNotIn(SuggestionKind.GRAPH_OUTDATED, self.kinds("/knowledge-graphs"))
        graph.unread_files.add(self.file("later.md"))
        self.assertIn(SuggestionKind.GRAPH_OUTDATED, self.kinds("/knowledge-graphs"))

    def test_dismissing_one_shows_the_next_of_its_kind(self):
        self.outdated_graph("Pensions")
        self.outdated_graph("Letters")
        first = self.shown("/knowledge-graphs")[0]
        self.answer(first, "dismissed")
        second = self.shown("/knowledge-graphs")[0]
        self.assertEqual(second["kind"], SuggestionKind.GRAPH_OUTDATED)
        self.assertNotEqual(second["subject"], first["subject"])

    def test_a_dismissed_suggestion_returns_after_a_rest(self):
        for index in range(UNSORTED_FILES):
            self.file(f"{index}.md")
        self.answer(self.shown("/files")[0], "dismissed")
        self.assertNotIn(SuggestionKind.FILES_UNSORTED, self.kinds("/files"))
        AssistantSuggestionAnswer.objects.update(
            updated_at=timezone.now() - timedelta(days=SUGGESTION_REST_DAYS + 1)
        )
        self.assertIn(SuggestionKind.FILES_UNSORTED, self.kinds("/files"))

    def test_a_kind_can_be_turned_off_and_back_on(self):
        path = "/knowledge-graphs"
        self.outdated_graph("Pensions")
        self.answer(self.shown(path)[0], "muted")
        self.outdated_graph("Letters")
        self.assertNotIn(SuggestionKind.GRAPH_OUTDATED, self.kinds(path))
        muted = self.client.get(f"{URL}muted/").json()
        self.assertEqual([item["kind"] for item in muted], ["graph_outdated"])
        self.client.force_authenticate(self.other)
        self.client.delete(f"{URL}muted/graph_outdated/")
        self.assertNotIn(SuggestionKind.GRAPH_OUTDATED, self.kinds(path))
        self.client.delete(f"{URL}muted/graph_outdated/")
        self.assertIn(SuggestionKind.GRAPH_OUTDATED, self.kinds(path))

    def test_nothing_is_raised_when_proactive_help_is_off(self):
        self.outdated_graph()
        self.user.proactive_help = ProactiveHelp.OFF
        self.assertEqual(self.shown("/knowledge-graphs"), [])

    def test_signed_out_requests_are_refused(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(URL).status_code, 401)


class PrepareSuggestionTests(SuggestionTestCase):
    def test_augmented_gets_a_card_and_can_undo_it(self):
        chat, path = self.reading_chat()
        read = chat.selected_file_ids
        response = self.prepare(self.shown(path)[0], path)
        self.assertEqual(response.status_code, 201)
        card = response.json()["proposals"][0]
        self.assertEqual(card["status"], ProposalStatus.PENDING)
        chat.refresh_from_db()
        self.assertEqual(chat.selected_file_ids, read)

        self.client.post(f"/api/assistant/proposals/{card['id']}/apply/", format="json")
        chat.refresh_from_db()
        self.assertEqual(
            (chat.selected_file_ids, chat.selected_embedding_ids), ([], read)
        )
        undo_actions(self.user, card["id"])
        chat.refresh_from_db()
        self.assertEqual(
            (chat.selected_file_ids, chat.selected_embedding_ids), (read, [])
        )
        self.assertEqual(self.kinds(path), [])

    def test_files_without_an_index_keep_being_read(self):
        chat, path = self.reading_chat()
        stored = self.file("notes.md", status=FileStatus.STORED)
        searched = chat.selected_file_ids
        chat.selected_file_ids = [*searched, stored.id]
        chat.save(update_fields=["selected_file_ids"])
        card = self.prepare(self.shown(path)[0], path).json()["proposals"][0]
        apply_actions(self.user, card["id"])
        chat.refresh_from_db()
        self.assertEqual(
            (chat.selected_file_ids, chat.selected_embedding_ids),
            ([stored.id], searched),
        )

    def test_a_folder_with_an_unindexed_file_keeps_being_read(self):
        chat, path = self.reading_chat()
        whole, partial = (
            Folder.objects.create(user=self.user, name=name)
            for name in ("Whole", "Partial")
        )
        whole.files.add(self.file("a.md"))
        partial.files.add(self.file("b.md"), self.file("c", status=FileStatus.STORED))
        chat.selected_read_folder_ids = [whole.id, partial.id]
        chat.save(update_fields=["selected_read_folder_ids"])
        card = self.prepare(self.shown(path)[0], path).json()["proposals"][0]
        apply_actions(self.user, card["id"])
        chat.refresh_from_db()
        self.assertEqual(
            (chat.selected_read_folder_ids, chat.selected_folder_ids),
            ([partial.id], [whole.id]),
        )
        undo_actions(self.user, card["id"])
        chat.refresh_from_db()
        self.assertCountEqual(chat.selected_read_folder_ids, [whole.id, partial.id])

    def test_a_second_click_does_not_repeat_the_change(self):
        _, path = self.reading_chat()
        suggestion = self.shown(path)[0]
        self.assertEqual(self.prepare(suggestion, path).status_code, 201)
        self.assertEqual(self.prepare(suggestion, path).status_code, 404)
        self.assertEqual(AssistantProposal.active_objects.count(), 1)

    def test_repeated_sources_become_a_project(self):
        source = self.file()
        PersonalProject.active_objects.create(user=self.user, name="Paul Barnwell")
        chats = [
            self.chat(selected_embedding_ids=[source.id])
            for _ in range(REPEATED_SETUP_CHATS)
        ]
        suggestion = self.shown("/projects")[0]
        self.assertEqual(suggestion["kind"], SuggestionKind.REPEATED_SETUP)
        card = self.prepare(suggestion, "/projects").json()["proposals"][0]
        apply_actions(self.user, card["id"])
        project = PersonalProject.active_objects.latest("id")
        # The user's own project of that name is not touched.
        self.assertEqual(project.name, "Paul Barnwell 2")
        self.assertEqual(list(project.files.all()), [source])
        self.assertEqual(
            Conversation.active_objects.filter(project=project).count(), len(chats)
        )

    def test_another_users_suggestion_or_a_stale_one_is_not_found(self):
        chat, path = self.reading_chat()
        suggestion = self.shown(path)[0]
        self.client.force_authenticate(self.other)
        self.assertEqual(self.prepare(suggestion, path).status_code, 404)
        self.client.force_authenticate(self.user)
        chat.selected_file_ids = []
        chat.save(update_fields=["selected_file_ids"])
        self.assertEqual(self.prepare(suggestion, path).status_code, 404)
        self.assertFalse(AssistantMessage.active_objects.exists())
