"""Suggestions: what is raised, for whom, and what the user's answer does."""

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from agents.models import Agent
from assistant.constants import (
    GRAPH_WORTHY_FILES,
    HEAVY_PROMPT_TOKENS,
    LONG_CHAT_MESSAGES,
    MAX_ACCOUNT_SUGGESTIONS,
    NEW_ACCOUNT_CHATS,
    REPEATED_QUESTION_CHATS,
    REPEATED_RUNS,
    REPEATED_SETUP_CHATS,
    REPEATED_TOOLS_CHATS,
    SORTING_REST_DAYS,
    SUGGESTION_REST_DAYS,
    UNSORTED_FILES,
    UNUSED_FILES,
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
from prompts.models import Prompt
from users.constants import ProactiveHelp
from workflows.constants import WorkflowRunStepStatus
from workflows.models import BatchRun, Workflow, WorkflowRun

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

    def standing_out(self, chat=None):
        """What Ask DARE finds when it looks through the whole account."""
        found = execute_account_tool(
            "list_suggestions", {"conversation_id": chat}, self.user
        )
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
        found = execute_account_tool("list_suggestions", {}, self.user)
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

    def test_the_tool_knows_every_page_and_what_was_put_off(self):
        _, heavy = self.reading_chat()
        for index in range(UNSORTED_FILES):
            self.file(f"{index}.md")
        [unsorted, unused, *_] = self.shown("/files")
        self.answer(unsorted, "dismissed")
        chat = self.shown(heavy)[0]["title"]
        titles = [unsorted["title"], unused["title"]]
        self.assertLessEqual(set(titles), set(self.standing_out()))
        self.assertNotIn(chat, self.standing_out())
        self.assertIn(chat, self.standing_out(heavy.rpartition("/")[2]))

    def test_many_of_one_kind_do_not_push_out_another(self):
        for index in range(MAX_ACCOUNT_SUGGESTIONS):
            self.outdated_graph(f"Graph {index}")
        unused = self.shown("/files")[0]["title"]
        self.assertIn(unused, self.standing_out())

    def test_the_tool_tells_of_a_low_wallet_before_it_is_empty(self):
        Wallet.objects.filter(user=self.user).update(balance=Decimal("0.40"))
        self.assertEqual(self.standing_out(), ["Your wallet is down to $0.40"])

    def chats_of_an_established_account(self):
        for _ in range(NEW_ACCOUNT_CHATS):
            self.chat()


class IdeaTests(SuggestionTestCase):
    """What a page suggests to someone who already uses DARE."""

    def setUp(self):
        super().setUp()
        for _ in range(NEW_ACCOUNT_CHATS):
            self.chat()
        Prompt.active_objects.create(user=self.user, title="Mine", content="Be brief.")
        Agent.active_objects.create(user=self.user, name="Reader")

    def ask_first(self, question, times):
        for _ in range(times):
            Message.active_objects.create(
                conversation=self.chat(),
                sender_type=SenderType.PLAYER,
                message=question,
            )

    def folder(self, documents, name="Transit"):
        folder = Folder.objects.create(user=self.user, name=name)
        folder.files.add(*(self.file(f"{name} {i}.md") for i in range(documents)))
        return folder

    def test_files_nothing_uses_are_raised_in_sources_and_in_a_new_chat(self):
        folder = self.folder(1, "Read by a chat")
        searched, in_project, *unused = (
            self.file(f"{i}.md") for i in range(UNUSED_FILES + 2)
        )
        self.chat(selected_embedding_ids=[searched.id])
        self.chat(selected_read_folder_ids=[folder.id])
        PersonalProject.active_objects.create(user=self.user, name="P").files.add(
            in_project
        )
        for path in ("/files", f"/conversation/{self.chat().conversation_id}"):
            [idea] = self.shown(path)
            self.assertEqual(idea["kind"], SuggestionKind.FILES_UNUSED)
            self.assertIn(f"{UNUSED_FILES} of your files", idea["title"])
        # A file that is no longer picked was still asked about.
        Message.active_objects.create(
            conversation=self.chat(), sender_type=SenderType.PLAYER, message="Sum it up"
        ).files.add(unused[0])
        self.assertEqual(self.kinds("/files"), [])

    def test_pictures_are_no_documents_for_a_graph(self):
        folder = self.folder(GRAPH_WORTHY_FILES)
        File._base_manager.filter(folders=folder).update(is_media=True)
        self.assertEqual(self.kinds("/knowledge-graphs"), ["page_tour"])

    def test_without_sources_nothing_about_them_is_raised(self):
        self.folder(max(GRAPH_WORTHY_FILES, UNUSED_FILES))
        FeatureFlag.objects.filter(key=ENABLE_RAG).update(default_enabled=False)
        self.assertEqual(self.kinds("/files"), [])

    def test_a_folder_without_a_graph_is_offered_one(self):
        folder = self.folder(GRAPH_WORTHY_FILES)
        self.assertIn(SuggestionKind.FOLDER_TO_GRAPH, self.kinds("/files"))
        [idea] = self.shown("/knowledge-graphs")[:1]
        self.assertEqual(
            idea["action"]["target"], "Build a knowledge graph from my folder “Transit”"
        )
        graph = KnowledgeGraph.objects.create(
            user=self.user, name="Buses", status=GraphStatus.READY
        )
        graph.files.set(folder.files.all())
        self.assertEqual(self.kinds("/knowledge-graphs"), [SuggestionKind.GRAPH_UNUSED])
        self.chat(selected_graph_ids=[graph.id])
        self.assertEqual(self.kinds("/knowledge-graphs"), [])

    def test_a_chat_is_offered_the_project_that_has_all_its_files(self):
        inside, outside = self.file("a.md"), self.file("b.md")
        project = PersonalProject.active_objects.create(user=self.user, name="Buses")
        project.files.add(inside)
        chat = self.chat(title="Routes", selected_embedding_ids=[inside.id])
        path = f"/conversation/{chat.conversation_id}"
        [idea] = self.shown(path)
        self.assertEqual(idea["kind"], SuggestionKind.CHAT_FITS_PROJECT)
        card = self.prepare(idea, path).json()["proposals"][0]
        apply_actions(self.user, card["id"])
        chat.refresh_from_db()
        self.assertEqual(chat.project, project)

        other = self.chat(selected_embedding_ids=[inside.id, outside.id])
        self.assertEqual(self.kinds(f"/conversation/{other.conversation_id}"), [])

    def test_a_question_typed_again_and_again_is_offered_as_a_prompt(self):
        question = "Turn these meeting notes into a list of action items with owners."
        self.ask_first(question, REPEATED_QUESTION_CHATS - 1)
        self.ask_first("Hello again", REPEATED_QUESTION_CHATS)
        self.assertEqual(self.kinds("/templates/prompts"), [])
        self.ask_first(question, 1)
        [idea] = self.shown("/templates/prompts")
        self.assertEqual(idea["kind"], SuggestionKind.REPEATED_QUESTION)
        self.assertIn(question, idea["action"]["target"])
        latest = Conversation.active_objects.latest("id").conversation_id
        self.assertEqual(
            self.kinds(f"/conversation/{latest}"), [SuggestionKind.REPEATED_QUESTION]
        )
        self.assertEqual(self.kinds("/templates/prompts", self.other), ["page_tour"])

        Prompt.active_objects.create(user=self.user, title="Notes", content=question)
        self.assertEqual(self.kinds("/templates/prompts"), [])

    def test_tools_most_chats_have_on_are_offered_as_an_agent(self):
        for _ in range(REPEATED_TOOLS_CHATS):
            self.chat(web_search_enabled=True)
        [idea] = self.shown("/templates/agents")
        self.assertEqual(
            idea["title"], f"{REPEATED_TOOLS_CHATS} recent chats have web search on"
        )
        Agent.active_objects.create(
            user=self.user, name="Searcher", enable_web_search=True
        )
        self.assertEqual(self.kinds("/templates/agents"), [])

    def test_runs_one_by_one_are_offered_a_batch(self):
        workflow = Workflow.objects.create(user=self.user)
        run = {"workflow": workflow, "user": self.user}
        for _ in range(REPEATED_RUNS):
            WorkflowRun.objects.create(status=WorkflowRunStepStatus.FAILED, **run)
        self.assertEqual(self.kinds("/workflows"), [])
        WorkflowRun.objects.update(status=WorkflowRunStepStatus.COMPLETED)
        self.assertEqual(self.kinds("/workflows"), [SuggestionKind.WORKFLOW_ONE_BY_ONE])
        Workflow.objects.update(manual_mode_enabled=True)
        self.assertEqual(self.kinds("/workflows"), [])
        Workflow.objects.update(manual_mode_enabled=False)
        batch = BatchRun.objects.create(workflow=workflow, user=self.user)
        WorkflowRun.objects.create(batch_run=batch, **run)
        self.assertEqual(self.kinds("/workflows"), [])

    def test_a_page_never_used_offers_its_tour_once(self):
        self.assertEqual(self.kinds("/templates/prompts"), [])
        [tour] = self.shown("/workflows")
        self.assertEqual(tour["title"], "New to Workflows?")
        self.answer(tour, "accepted")
        AssistantSuggestionAnswer.objects.update(
            updated_at=timezone.now() - timedelta(days=SUGGESTION_REST_DAYS + 1)
        )
        self.assertEqual(self.kinds("/workflows"), [])


class SuggestionAnswerTests(SuggestionTestCase):
    def test_sorting_is_raised_again_soon_after_a_yes(self):
        for index in range(UNSORTED_FILES):
            self.file(f"{index}.md")
        sorting = self.shown("/files")[0]
        self.assertEqual(sorting["kind"], SuggestionKind.FILES_UNSORTED)
        for answer, comes_back in (("accepted", True), ("dismissed", False)):
            with self.subTest(answer):
                self.answer(sorting, answer)
                self.assertNotIn(SuggestionKind.FILES_UNSORTED, self.kinds("/files"))
                AssistantSuggestionAnswer.objects.update(
                    updated_at=timezone.now() - timedelta(days=SORTING_REST_DAYS + 1)
                )
                shown = SuggestionKind.FILES_UNSORTED in self.kinds("/files")
                self.assertEqual(shown, comes_back)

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
    def test_a_prepared_change_is_a_card_that_can_be_undone(self):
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
