"""The DARE MCP: every listed action really runs, undoes itself, stays within the
user's own things, and never does what the catalog promises to leave out."""

from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import SimpleTestCase, TestCase, override_settings
from redis.exceptions import RedisError

from agents.models import Agent
from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import create_artifact_sync
from conversations.constants import RagMode
from conversations.models import LLM, Conversation, EnsemblePreset, Message
from feature_flags.models import FeatureFlag
from files.constants import FileStatus
from files.models import File, Folder, Tag
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph, RelationLabel
from libraries.models import SharedLibrary
from mcp.domain.action_search import best_matches
from mcp.domain.dare_actions import LeftOut
from mcp.services import dare_actions
from mcp.services.action_catalog import catalog
from mcp.services.dare_actions import ActionInvalid
from mcp.services.dare_api import ApiRefused
from projects.models import PersonalProject
from prompts.models import Prompt, PublishedPrompt
from workflows.models import Workflow, WorkflowRun

User = get_user_model()

NEVER = ("billing", "/users/", "api-keys", "purge", "delete", "trash", "clear")


class CatalogTests(SimpleTestCase):
    def setUp(self):
        self.actions = catalog().actions

    def test_every_note_fits_its_endpoint(self):
        found = catalog()
        self.assertEqual((found.stale_notes, found.unreadable), ((), ()))
        wrong = {LeftOut.BROKEN, LeftOut.SAME_NAME}
        self.assertFalse(wrong & {reason for _, reason in found.left_out})

    def test_no_action_deletes(self):
        for action in self.actions.values():
            with self.subTest(action.name):
                self.assertIn(action.method, ("GET", "POST", "PATCH"))
                if not action.reads:
                    self.assertFalse([word for word in NEVER if word in action.path])

    def test_a_card_names_what_it_does(self):
        for action in self.actions.values():
            if not action.reads:
                with self.subTest(action.name):
                    shown = dict.fromkeys(action.inputs, "x")
                    self.assertTrue(action.title.format_map(shown))

    def test_no_action_touches_how_much_the_assistant_may_do(self):
        inputs = {name for action in self.actions.values() for name in action.inputs}
        self.assertFalse(
            inputs & {"interaction_mode", "approved_tools", "manual_tools"}
        )


class SearchTests(SimpleTestCase):
    def test_what_people_ask_finds_the_action(self):
        for request, name in (
            ("open a new chat about a file", "start_chat"),
            ("summarize my document", "start_chat"),
            ("build a knowledge graph from files", "create_graph"),
            ("write a prompt", "create_prompt"),
            ("improve my prompt", "edit_prompt"),
            ("rename a chat", "change_chat"),
            ("share a prompt with a colleague", "share_prompt"),
            ("which files mention zoning", "search_inside_files"),
            ("restore a deleted file", "restore_files"),
            ("what did a workflow run produce", "read_workflow_run"),
            ("what is new in DARE", "read_release_notes"),
            ("find an earlier conversation about budgets", "search_past_chats"),
        ):
            with self.subTest(request):
                found = [
                    a.name for a in best_matches(request, catalog().actions.values(), 8)
                ]
                self.assertIn(name, found[:4])

    def test_nothing_in_common_finds_nothing(self):
        self.assertEqual(
            best_matches("quantum zebra", catalog().actions.values(), 8), []
        )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ActionTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        FeatureFlag.objects.update(default_enabled=True)
        cls.user = User.objects.create_user(email="actions@example.com", password="x")
        cls.other = User.objects.create_user(
            email="colleague@example.com", password="x"
        )
        cls.model = LLM.objects.create(name="M", identifier="m", provider="openai")
        cls.mine = cls.things_of(cls.user)
        cls.theirs = cls.things_of(cls.other)

    @staticmethod
    def things_of(user):
        def file(name, **more):
            return File.active_objects.create(
                user=user,
                name=name,
                file=f"files/{name}",
                status=FileStatus.PROCESSED,
                **more,
            )

        prompt = Prompt.active_objects.create(user=user, title="Tutor", content="Old")
        public = Prompt.active_objects.create(user=user, title="Open", content="Text")
        graph = KnowledgeGraph.objects.create(user=user, name="Housing")
        report = file("report.pdf")
        graph.files.add(report)
        RelationLabel.objects.create(graph=graph, name="funded_by")
        workflow = Workflow.active_objects.create(user=user)
        chat = Conversation.active_objects.create(user=user, title="Zoning")
        Message.active_objects.create(conversation=chat, message="Hello", sender_type=1)
        create_artifact_sync(
            conversation=chat,
            message=None,
            title="Visits",
            content="bars()",
            kind=ArtifactKind.VISUAL,
            source_tool="make",
        )
        return {
            "chat": chat.conversation_id,
            "file": report.pk,
            "deleted_file": file("old.pdf", is_deleted=True).pk,
            "folder": Folder.objects.create(user=user, name="Reports").pk,
            "tag": Tag.objects.create(user=user, label=f"tag {user.pk}").pk,
            "graph": graph.pk,
            "project": PersonalProject.active_objects.create(
                user=user, name="Studio"
            ).pk,
            "prompt": prompt.pk,
            "public_prompt": public.pk,
            "library_prompt": PublishedPrompt.active_objects.create(prompt=public).pk,
            "agent": Agent.active_objects.create(
                user=user, name="Reader", prompt=prompt
            ).pk,
            "workflow": workflow.pk,
            "run": WorkflowRun.objects.create(user=user, workflow=workflow).pk,
            "memory": str(uuid4()),
            "brief": EnsemblePreset.active_objects.create(user=user, name="Critics").pk,
            "library": SharedLibrary.active_objects.create(
                slug=f"library-{user.pk}", name="Pensions"
            ).pk,
        }

    def inputs_for(self, action, things):
        """Every input of the action, filled in; ids are of ``things``."""

        def value(name, spec):
            if spec.kind:
                key = spec.kind.replace(" ", "_")
                key = {"knowledge_graph": "graph", "panel_brief": "brief"}.get(key, key)
                key = "library" if key == "shared_library" else key
                if spec.kind == "model":
                    return self.model.pk
                if action.name == "unpublish_prompt":
                    key = "public_prompt"
                found = things[key]
                return [found] if spec.schema["type"] == "array" else found
            if name == "run_id":
                return things["run"]
            if name == "object_id":
                return str(things["workflow"])
            if name == "emails":
                return [self.other.email]
            if name in ("since", "until"):
                return "2026-12-01"
            if name in action.inputs and action.flips == name:
                return True
            kind = spec.schema["type"]
            if "enum" in spec.schema:
                return spec.schema["enum"][-1]
            if kind == "array":
                return ["First", "Second"]
            return {
                "boolean": True,
                "integer": spec.schema.get("maximum"),
                "number": 1.5,
                "string": f"New {name}",
            }[kind]

        return {
            name: value(name, spec)
            for name, spec in action.inputs.items()
            if (action.name, name) not in NOT_HERE
        }


# Refused, and rightly so, with the set-up these tests share.
NOT_HERE = {("read_graph_relationships", "new_files_only")}
NEED_MORE = {
    "correct_memory",
    "share_chat_with_group",
    "share_project_with_group",
    "share_prompt_with_group",
    "share_workflow_with_group",
}


@patch("knowledge_graph.api.views.enqueue")
class EveryActionTests(ActionTestCase):
    def test_every_action_runs_and_undo_puts_everything_back(self, _enqueue):
        for action in catalog().actions.values():
            if action.name in NEED_MORE:
                continue
            with self.subTest(action.name), transaction.atomic():
                inputs = self.inputs_for(action, self.mine)
                price = patch.object(dare_actions, "price_now", return_value=0.02)
                with price:
                    prepared = dare_actions.prepare(self.user, action.name, inputs)
                self.assertNotIn("{", prepared.title)
                outcome = dare_actions.run(self.user, action.name, inputs)
                self.assertNotIn("{", outcome.page)
                self.assertAnswerHolds(action, outcome.result)
                if action.can_undo:
                    before, after = outcome.before, outcome.after
                    self.assertTrue(action.undone_by or before != after)
                    dare_actions.undo(self.user, action.name, inputs, before, after)
                if action.can_undo and not action.undone_by:
                    now = dare_actions._fields(self.user, action, inputs, before)
                    self.assertEqual(now, before)
                transaction.set_rollback(True)

    def assertAnswerHolds(self, action, result):
        """The fields the catalog promises the model are really in the answer."""
        if isinstance(result, dict) and "items" in result and "shown" in result:
            result = result["items"][0] if result["items"] else None
        if action.shows and isinstance(result, dict):
            self.assertEqual(set(action.shows) - result.keys(), set())

    def test_a_folder_name_that_is_taken_is_refused(self, _enqueue):
        Folder.objects.create(user=self.user, name="Taken")
        inputs = {"folder_id": self.mine["folder"], "name": "Taken"}
        with self.assertRaisesRegex(ApiRefused, "already exists"):
            dare_actions.run(self.user, "rename_folder", inputs)

    def test_another_users_things_are_out_of_reach(self, enqueue):
        for action in catalog().actions.values():
            kinds = {spec.kind for spec in action.inputs.values() if spec.kind}
            if not kinds or kinds <= {"shared library", "library prompt"}:
                continue
            with self.subTest(action.name):
                inputs = self.inputs_for(action, self.theirs)
                with self.assertRaisesRegex(ActionInvalid, "the user has no"):
                    dare_actions.prepare(self.user, action.name, inputs)
                # Nor does the API itself let it through, whatever was checked before.
                if action.path_inputs or "object_id" in inputs:
                    with self.assertRaises(ApiRefused):
                        dare_actions.run(self.user, action.name, inputs)
        enqueue.assert_not_called()


class CareTests(ActionTestCase):
    """What must never go wrong, whatever the model asks for."""

    def change_title(self, title="Better"):
        inputs = {"prompt_id": self.mine["prompt"], "title": title}
        return inputs, dare_actions.run(self.user, "edit_prompt", inputs)

    def test_undo_never_overwrites_a_later_change(self):
        inputs, outcome = self.change_title()
        prompts = Prompt.active_objects.filter(pk=self.mine["prompt"])
        undo = (self.user, "edit_prompt", inputs, outcome.before, outcome.after)
        prompts.update(title="By hand")
        with self.assertRaisesRegex(ApiRefused, "changed again since"):
            dare_actions.undo(*undo)
        self.assertEqual(prompts.get().title, "By hand")
        # A change to something else in it is no reason to refuse, and stays.
        prompts.update(title="Better", content="By hand")
        dare_actions.undo(*undo)
        prompt = prompts.get()
        self.assertEqual((prompt.title, prompt.content), ("Tutor", "By hand"))

    def test_a_card_knows_whether_others_see_the_change(self):
        chat, prompt = self.mine["chat"], self.mine["prompt"]
        chat_change = ("change_chat", {"conversation_id": chat, "title": "New"})
        prompt_change = ("edit_prompt", {"prompt_id": prompt, "title": "New"})
        public_change = (
            "edit_prompt",
            {"prompt_id": self.mine["public_prompt"], "title": "New"},
        )

        def asks(change):
            return dare_actions.prepare(self.user, *change).seen_by_others

        self.assertFalse(asks(chat_change) or asks(prompt_change))
        self.assertTrue(asks(public_change))
        Conversation.active_objects.filter(conversation_id=chat).update(
            is_published=True
        )
        share = {"object_id": prompt, "emails": [self.other.email]}
        dare_actions.run(self.user, "share_prompt", share)
        self.assertTrue(asks(chat_change) and asks(prompt_change))

    def test_a_share_that_reaches_nobody_is_a_failure(self):
        inputs = {"object_id": self.mine["prompt"], "emails": ["typo@example.com"]}
        with self.assertRaisesRegex(ApiRefused, "typo@example.com"):
            dare_actions.run(self.user, "share_prompt", inputs)
        inputs["emails"].append(self.other.email)
        notes = dare_actions.run(self.user, "share_prompt", inputs).notes
        self.assertEqual(len(notes), 1)
        self.assertIn("typo@example.com", notes[0])

    def test_the_price_is_that_of_what_was_asked(self):
        estimate = {"build": {"cost": 2.0}, "new_files": {"cost": 0.1}}
        inputs = {"graph_id": self.mine["graph"]}
        with patch.object(dare_actions, "call_api", return_value=estimate):
            name = "read_graph_relationships"
            self.assertEqual(dare_actions.price_now(self.user, name, inputs), 2.0)
            inputs["new_files_only"] = True
            self.assertEqual(dare_actions.price_now(self.user, name, inputs), 0.1)
            estimate["new_files"] = None
            with self.assertRaisesRegex(ApiRefused, "not known right now"):
                dare_actions.price_now(self.user, name, inputs)

    def test_a_memory_is_shown_as_it_is_before_it_is_corrected(self):
        inputs = {"memory_id": "m1", "content": "Lives in Pittsburgh"}
        with patch.object(
            dare_actions, "get_item", return_value={"content": "Lives in Erie"}
        ):
            details = dare_actions.prepare(self.user, "correct_memory", inputs).details
        self.assertEqual(
            [(d.label, d.value) for d in details],
            [("Says now", "Lives in Erie"), ("Will say", "Lives in Pittsburgh")],
        )
        with self.assertRaisesRegex(ActionInvalid, "no memory with id m1"):
            dare_actions.prepare(self.user, "correct_memory", inputs)

    def test_a_chat_without_graphs_stops_searching_by_graph(self):
        chat = Conversation.active_objects.filter(conversation_id=self.mine["chat"])
        inputs = {
            "conversation_id": self.mine["chat"],
            "selected_graph_ids": [self.mine["graph"]],
        }
        dare_actions.run(self.user, "change_chat", inputs)
        self.assertEqual(chat.get().rag_mode, "graph")
        dare_actions.run(self.user, "change_chat", {**inputs, "selected_graph_ids": []})
        self.assertEqual(chat.get().rag_mode, "advanced")

    def test_a_graph_whose_job_cannot_start_says_so(self):
        down = patch("knowledge_graph.api.views.enqueue", side_effect=RedisError)
        inputs = {"name": "New", "file_ids": [self.mine["file"]]}
        with down, self.captureOnCommitCallbacks(execute=True):
            dare_actions.run(self.user, "create_graph", inputs)
        graph = KnowledgeGraph.objects.get(user=self.user, name="New")
        self.assertEqual(graph.status, GraphStatus.FAILED)
        self.assertIn("could not start", graph.error)


class RunTests(ActionTestCase):
    def test_a_chat_opens_with_its_file_picked_and_only_that(self):
        inputs = {
            "title": "Report",
            "question": "What changed in 2025?",
            "selected_embedding_ids": [self.mine["file"]],
        }
        prepared = dare_actions.prepare(self.user, "start_chat", inputs)
        self.assertEqual(
            [(d.label, d.value) for d in prepared.details],
            [("Your question", "What changed in 2025?"), ("Searches in", "report.pdf")],
        )
        outcome = dare_actions.run(self.user, "start_chat", inputs)
        chat = Conversation.active_objects.get(user=self.user, title="Report")
        self.assertEqual(chat.selected_embedding_ids, [self.mine["file"]])
        self.assertEqual(outcome.page, f"/conversation/{chat.conversation_id}")
        self.assertFalse(chat.messages.exists())

    def test_what_was_chosen_wins_over_the_users_and_the_projects_defaults(self):
        mine, other = self.mine, Prompt.active_objects.get(
            pk=self.mine["public_prompt"]
        )
        self.user.default_prompt = other
        self.user.save()
        project = PersonalProject.active_objects.get(pk=mine["project"])
        project.prompt = other
        project.web_search_enabled = project.artifacts_enabled = True
        project.save()
        project.files.add(mine["file"])
        second = File.active_objects.create(
            user=self.user,
            name="b.pdf",
            file="files/b.pdf",
            status=FileStatus.PROCESSED,
        )
        for inputs, prompt, files in (
            ({}, other.pk, [mine["file"]]),
            (
                {
                    "prompt_id": mine["prompt"],
                    "selected_embedding_ids": [second.pk],
                    "web_search_enabled": False,
                },
                mine["prompt"],
                [second.pk],
            ),
        ):
            with self.subTest(files=files):
                inputs = {"title": "A", "project": project.pk, **inputs}
                page = dare_actions.run(self.user, "start_chat", inputs).page
                chat = Conversation.active_objects.get(
                    conversation_id=page.split("/")[-1]
                )
                self.assertEqual(chat.prompt_id, prompt)
                self.assertEqual(
                    chat.selected_file_ids + chat.selected_embedding_ids, files
                )
                self.assertEqual(
                    chat.web_search_enabled, "web_search_enabled" not in inputs
                )
                self.assertTrue(chat.artifacts_enabled)

    def test_a_new_chat_starts_on_the_model_used_last(self):
        model = LLM.objects.create(name="Haiku", identifier="h", provider="anthropic")
        chat = Conversation.active_objects.get(conversation_id=self.mine["chat"])
        Message.active_objects.create(
            conversation=chat, message="Hi", sender_type=2, llm=model
        )

        def details(**inputs):
            inputs = {"title": "A", **inputs}
            found = dare_actions.prepare(self.user, "start_chat", inputs).details
            return {detail.label: detail.value for detail in found}

        self.assertEqual(details(), {"Model": "Haiku"})
        self.assertNotIn("Model", details(project=self.mine["project"]))
        LLM.objects.filter(pk=model.pk).update(is_active=False)
        self.assertEqual(details(), {})

    def test_a_chat_searches_the_way_that_was_asked_for(self):
        inputs = {"title": "A", "rag_mode": "agentic"}
        prepared = dare_actions.prepare(self.user, "start_chat", inputs)
        shown = {detail.label: detail.value for detail in prepared.details}
        self.assertEqual(shown["How it searches"], "Autonomous")
        page = dare_actions.run(self.user, "start_chat", inputs).page
        chat = Conversation.active_objects.get(conversation_id=page.split("/")[-1])
        self.assertEqual(chat.rag_mode, RagMode.AGENTIC)

        # Taking its graph away would set the usual search; the user named another.
        inputs = {
            "conversation_id": chat.conversation_id,
            "selected_graph_ids": [],
            "rag_mode": "naive",
        }
        dare_actions.run(self.user, "change_chat", inputs)
        chat.refresh_from_db()
        self.assertEqual(chat.rag_mode, RagMode.NAIVE)

    def test_a_question_alone_leaves_nothing_to_undo(self):
        inputs = {"conversation_id": self.mine["chat"], "question": "Make slides"}
        asked = dare_actions.prepare(self.user, "change_chat", inputs)
        self.assertFalse(asked.can_undo)
        self.assertEqual(asked.effect, "adds")
        inputs["artifacts_enabled"] = True
        self.assertTrue(dare_actions.prepare(self.user, "change_chat", inputs).can_undo)

    def test_inputs_are_checked_before_anything_is_offered(self):
        for inputs, problem in (
            ({}, "title"),
            ({"title": ""}, "title"),
            ({"title": "A", "interaction_mode": "automated"}, "interaction_mode"),
            ({"title": "A", "selected_file_ids": [987654]}, "no file with id 987654"),
        ):
            with self.subTest(problem):
                with self.assertRaisesRegex(ActionInvalid, problem):
                    dare_actions.prepare(self.user, "start_chat", inputs)
        with self.assertRaisesRegex(ActionInvalid, "say what should change"):
            dare_actions.prepare(
                self.user, "change_chat", {"conversation_id": self.mine["chat"]}
            )
        with self.assertRaisesRegex(ActionInvalid, "no action"):
            dare_actions.prepare(self.user, "delete_files", {})

    def test_a_feature_that_is_off_offers_nothing(self):
        FeatureFlag.objects.filter(key="enable_rag").update(default_enabled=False)
        self.assertNotIn("create_graph", dare_actions.available_actions(self.user))
        self.assertIn("create_prompt", dare_actions.available_actions(self.user))
        with self.assertRaises(ApiRefused):
            dare_actions.run(
                self.user,
                "create_graph",
                {"name": "A", "file_ids": [self.mine["file"]]},
            )

    def test_a_graph_is_saved_before_its_job_starts(self):
        inputs = {"name": "New", "file_ids": [self.mine["file"]]}
        with patch("knowledge_graph.api.views.enqueue") as enqueue:
            with self.captureOnCommitCallbacks() as waiting:
                dare_actions.run(self.user, "create_graph", inputs)
            enqueue.assert_not_called()
            for start in waiting:
                start()
        graph = KnowledgeGraph.objects.get(user=self.user, name="New")
        self.assertEqual(enqueue.call_args.kwargs["job_id"], graph.job_id)

    def test_editing_the_default_prompt_keeps_it_the_default(self):
        prompt = Prompt.active_objects.get(pk=self.mine["prompt"])
        self.user.default_prompt = prompt
        self.user.save()
        inputs = {"prompt_id": prompt.pk, "content": "Better"}
        dare_actions.run(self.user, "edit_prompt", inputs)
        self.user.refresh_from_db()
        self.assertEqual(self.user.default_prompt_id, prompt.pk)

    def test_long_answers_are_cut_and_say_so(self):
        chat = Conversation.active_objects.get(conversation_id=self.mine["chat"])
        for number in range(30):
            Message.active_objects.create(
                conversation=chat, message=f"{number} " + "x" * 1500, sender_type=1
            )
        inputs = {"conversation_id": chat.conversation_id}
        answer = dare_actions.run(self.user, "read_chat", inputs).result
        self.assertLess(answer["shown"], answer["total"])
        self.assertTrue(answer["items"][-1]["message"].startswith("29 "))
