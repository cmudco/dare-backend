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
from assistant.services.proposal_service import undo_actions
from assistant.tests.test_assistant import AssistantTestCase
from billing.models import Wallet
from conversations.constants import ErrorCode, SenderType
from conversations.models import Conversation, Message
from feature_flags.constants import ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.models import FeatureFlag
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from projects.models import PersonalProject
from users.constants import InteractionMode, ProactiveHelp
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
    def test_a_failed_reply_is_raised_but_a_refused_send_is_not(self):
        chat = self.chat()
        path = f"/conversation/{chat.conversation_id}"
        for code, expected in (
            (ErrorCode.AI_RESPONSE_ERROR, [SuggestionKind.CHAT_FAILED]),
            # This one has its own alert.
            (ErrorCode.INSUFFICIENT_CREDITS, []),
        ):
            chat.last_error = {"code": code, "message": "x", "at": "2026-12-22T10:00"}
            chat.save(update_fields=["last_error"])
            self.assertEqual(self.kinds(path), expected)
        chat.last_error["code"] = ErrorCode.AI_RESPONSE_ERROR
        chat.save(update_fields=["last_error"])
        self.assertNotIn(SuggestionKind.CHAT_FAILED, self.kinds(path, user=self.other))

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
        graph = KnowledgeGraph.objects.create(
            user=self.user, name="Pensions", status=GraphStatus.AWAITING_APPROVAL
        )
        self.assertEqual(
            self.kinds("/knowledge-graphs"), [SuggestionKind.GRAPH_AWAITS_APPROVAL]
        )
        self.assertEqual(self.kinds(f"/knowledge-graphs/{graph.id}"), [])

    def test_a_workflow_is_raised_only_while_its_latest_run_failed(self):
        self.chats_of_an_established_account()
        workflow = Workflow.objects.create(user=self.user)
        run = {"workflow": workflow, "user": self.user}
        WorkflowRun.objects.create(status=WorkflowRunStepStatus.FAILED, **run)
        self.assertEqual(self.kinds("/workflows"), [SuggestionKind.WORKFLOW_FAILED])
        WorkflowRun.objects.create(status=WorkflowRunStepStatus.COMPLETED, **run)
        self.assertEqual(self.kinds("/workflows"), [])

    def test_old_failures_are_left_alone(self):
        self.chats_of_an_established_account()
        failed = self.file(status=FileStatus.FAILED)
        self.assertEqual(self.kinds("/files"), [SuggestionKind.FILES_FAILED])
        File._base_manager.filter(pk=failed.pk).update(
            updated_at=timezone.now() - timedelta(days=30)
        )
        self.assertEqual(self.kinds("/files"), [])

    def test_a_low_wallet_is_raised_before_it_is_empty(self):
        self.chats_of_an_established_account()
        Wallet.objects.filter(user=self.user).update(balance=Decimal("0.40"))
        self.assertEqual(
            self.shown("/billing")[0]["title"], "Your wallet is down to $0.40"
        )
        Wallet.objects.filter(user=self.user).update(balance=Decimal("4"))
        self.assertEqual(self.kinds("/billing"), [])

    def test_important_ones_come_first_and_a_page_shows_three(self):
        self.file(status=FileStatus.FAILED)
        for index in range(UNSORTED_FILES):
            self.file(f"{index}.md")
        self.assertEqual(
            self.kinds("/files"),
            [
                SuggestionKind.FILES_FAILED,
                SuggestionKind.FILES_UNSORTED,
                SuggestionKind.PAGE_TOUR,
            ],
        )

    def test_the_tool_sees_the_whole_account(self):
        self.file(status=FileStatus.FAILED)
        found = execute_account_tool(
            LIST_SUGGESTIONS, {}, self.user, InteractionMode.AUGMENTED
        )
        self.assertIn(
            "1 file couldn't be processed",
            [item["title"] for item in found["suggestions"]],
        )

    def chats_of_an_established_account(self):
        for _ in range(NEW_ACCOUNT_CHATS):
            self.chat()


class SuggestionAnswerTests(SuggestionTestCase):
    def test_dismissing_hides_one_failure_and_not_the_next(self):
        self.file(status=FileStatus.FAILED)
        self.answer(self.shown("/files")[0], "dismissed")
        self.assertNotIn(SuggestionKind.FILES_FAILED, self.kinds("/files"))
        self.file(status=FileStatus.FAILED)
        self.assertIn(SuggestionKind.FILES_FAILED, self.kinds("/files"))

    def test_dismissing_one_failed_workflow_shows_the_other(self):
        for _ in range(2):
            WorkflowRun.objects.create(
                workflow=Workflow.objects.create(user=self.user),
                user=self.user,
                status=WorkflowRunStepStatus.FAILED,
            )
        first = self.shown("/workflows")[0]
        self.answer(first, "dismissed")
        second = self.shown("/workflows")[0]
        self.assertEqual(second["kind"], SuggestionKind.WORKFLOW_FAILED)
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
        self.file(status=FileStatus.FAILED)
        self.answer(self.shown("/files")[0], "muted")
        self.file(status=FileStatus.FAILED)
        self.assertNotIn(SuggestionKind.FILES_FAILED, self.kinds("/files"))
        muted = self.client.get(f"{URL}muted/").json()
        self.assertEqual([item["kind"] for item in muted], ["files_failed"])
        self.client.force_authenticate(self.other)
        self.client.delete(f"{URL}muted/files_failed/")
        self.assertNotIn(SuggestionKind.FILES_FAILED, self.kinds("/files"))
        self.client.delete(f"{URL}muted/files_failed/")
        self.assertIn(SuggestionKind.FILES_FAILED, self.kinds("/files"))

    def test_nothing_is_raised_when_proactive_help_is_off(self):
        self.file(status=FileStatus.FAILED)
        self.user.proactive_help = ProactiveHelp.OFF
        self.assertEqual(self.shown("/files"), [])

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
        chat.interaction_mode = InteractionMode.AUTOMATED
        chat.save(update_fields=["selected_file_ids", "interaction_mode"])
        card = self.prepare(self.shown(path)[0], path).json()["proposals"][0]
        self.assertEqual(card["status"], ProposalStatus.APPLIED)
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
        chat.interaction_mode = InteractionMode.AUTOMATED
        chat.save(update_fields=["selected_read_folder_ids", "interaction_mode"])
        card = self.prepare(self.shown(path)[0], path).json()["proposals"][0]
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

    def test_manual_mode_explains_and_prepares_nothing(self):
        chat, path = self.reading_chat()
        chat.interaction_mode = InteractionMode.MANUAL
        chat.save(update_fields=["interaction_mode"])
        suggestion = self.shown(path)[0]
        self.assertEqual(suggestion["action"]["type"], "ask")
        self.assertEqual(self.prepare(suggestion, path).status_code, 404)
        self.assertFalse(AssistantProposal.active_objects.exists())

    def test_repeated_sources_become_a_project(self):
        source = self.file()
        PersonalProject.active_objects.create(user=self.user, name="Paul Barnwell")
        chats = [
            self.chat(selected_embedding_ids=[source.id])
            for _ in range(REPEATED_SETUP_CHATS)
        ]
        self.user.interaction_mode = InteractionMode.AUTOMATED
        self.user.save(update_fields=["interaction_mode"])
        suggestion = self.shown("/projects")[0]
        self.assertEqual(suggestion["kind"], SuggestionKind.REPEATED_SETUP)
        self.prepare(suggestion, "/projects")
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
