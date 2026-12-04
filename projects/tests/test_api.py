"""Personal projects: ownership, new-chat defaults, membership, deletion, memory scope."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from billing.constants import LiteLLMKeySourceChoice
from billing.models import LiteLLMKey
from conversations.constants import DEFAULT_MAX_INPUT_TOKENS
from conversations.models import LLM, Conversation
from core.services.token_counting import count_tokens
from files.constants import FileStatus
from files.models import File, Folder
from libraries.models import SharedLibrary, UserLibraryAccess
from memory.models import MemoryRecord
from memory.services.store import shortlist
from projects.constants import ProjectMemoryScope, ProjectSourceMode
from projects.models import PersonalProject
from projects.services.project_service import memory_scope_project_id
from prompts.models import Prompt
from workflows.constants import WorkflowKind
from workflows.models import Workflow

PROJECTS_URL = "/api/projects/"
CONVERSATIONS_URL = "/api/conversations/"


class ProjectTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.user = users.create_user(email="projects-owner@example.com", password="x")
        cls.other = users.create_user(email="projects-other@example.com", password="x")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def make_file(self, user, name, *, is_media=False, text=None):
        return File.active_objects.create(
            user=user,
            file=f"files/{name}",
            name=name,
            is_media=is_media,
            extracted_text=text,
        )

    def make_project(self, user=None, **fields):
        return PersonalProject.active_objects.create(
            user=user or self.user, name=fields.pop("name", "Grant"), **fields
        )


class ProjectCrudTests(ProjectTestCase):
    def test_create_trims_name_and_returns_counts(self):
        response = self.client.post(
            PROJECTS_URL, {"name": "  Grant proposal  "}, format="json"
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["name"], "Grant proposal")
        self.assertEqual(response.data["conversation_count"], 0)
        self.assertIsNotNone(response.data["last_activity_at"])

    def test_blank_name_is_rejected(self):
        response = self.client.post(PROJECTS_URL, {"name": "   "}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)

    def test_unauthenticated_request_is_401(self):
        self.client.force_authenticate(None)

        self.assertEqual(self.client.get(PROJECTS_URL).status_code, 401)

    def test_list_only_shows_own_projects(self):
        mine = self.make_project(name="Mine")
        self.make_project(user=self.other, name="Theirs")

        response = self.client.get(PROJECTS_URL)

        self.assertEqual([row["id"] for row in response.data], [mine.id])

    def test_other_users_project_is_404(self):
        theirs = self.make_project(user=self.other)
        url = f"{PROJECTS_URL}{theirs.id}/"

        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(
            self.client.patch(url, {"name": "x"}, format="json").status_code, 404
        )
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertTrue(PersonalProject.active_objects.filter(pk=theirs.pk).exists())

    def test_sources_must_belong_to_the_user(self):
        project = self.make_project()
        own_file = self.make_file(self.user, "own.pdf")
        their_file = self.make_file(self.other, "theirs.pdf")
        url = f"{PROJECTS_URL}{project.id}/"

        rejected = self.client.patch(url, {"file_ids": [their_file.id]}, format="json")
        accepted = self.client.patch(url, {"file_ids": [own_file.id]}, format="json")

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.data["file_ids"], [own_file.id])

    def test_libraries_must_be_added_by_the_user(self):
        project = self.make_project()
        added = SharedLibrary.active_objects.create(name="Pensions", slug="pensions")
        not_added = SharedLibrary.active_objects.create(name="Letters", slug="letters")
        UserLibraryAccess.active_objects.create(user=self.user, library=added)
        url = f"{PROJECTS_URL}{project.id}/"

        rejected = self.client.patch(
            url, {"library_ids": [not_added.id]}, format="json"
        )
        accepted = self.client.patch(url, {"library_ids": [added.id]}, format="json")

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.data["library_ids"], [added.id])


class ProjectChatTests(ProjectTestCase):
    def test_new_chat_in_project_preselects_files_folder_files_and_libraries(self):
        direct = self.make_file(self.user, "rfp.pdf")
        in_folder = self.make_file(self.user, "budget.pdf")
        media = self.make_file(self.user, "talk.mp3", is_media=True)
        unrelated = self.make_file(self.user, "other.pdf")
        folder = Folder.objects.create(user=self.user, name="Budget")
        folder.files.add(in_folder, media)
        library = SharedLibrary.active_objects.create(name="Pensions", slug="pensions")
        UserLibraryAccess.active_objects.create(user=self.user, library=library)
        project = self.make_project()
        project.files.add(direct)
        project.folders.add(folder)
        project.libraries.add(library)

        response = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )

        self.assertEqual(response.status_code, 201)
        conversation = Conversation.active_objects.get(
            conversation_id=response.data["conversation_id"]
        )
        self.assertEqual(conversation.project_id, project.id)
        self.assertEqual(
            sorted(conversation.selected_embedding_ids),
            sorted([direct.id, in_folder.id]),
        )
        self.assertNotIn(unrelated.id, conversation.selected_embedding_ids)
        self.assertEqual(conversation.selected_library_ids, [library.id])

    def test_chat_outside_a_project_keeps_empty_selections(self):
        response = self.client.post(CONVERSATIONS_URL, {}, format="json")

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data["project"])
        self.assertEqual(response.data["selected_embedding_ids"], [])

    def test_cannot_file_a_chat_under_another_users_project(self):
        theirs = self.make_project(user=self.other)

        response = self.client.post(
            CONVERSATIONS_URL, {"project": theirs.id}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("project", response.data)

    def test_move_chat_into_and_out_of_a_project(self):
        project = self.make_project()
        conversation = Conversation.active_objects.create(
            user=self.user, conversation_id="move-me"
        )
        url = f"{CONVERSATIONS_URL}{conversation.conversation_id}/"

        moved_in = self.client.patch(url, {"project": project.id}, format="json")
        listed = self.client.get(CONVERSATIONS_URL)
        moved_out = self.client.patch(url, {"project": None}, format="json")

        self.assertEqual(moved_in.data["project"], project.id)
        self.assertEqual(listed.data["results"][0]["project"], project.id)
        self.assertIsNone(moved_out.data["project"])
        conversation.refresh_from_db()
        self.assertIsNone(conversation.project_id)

    def test_conversation_list_filters_to_one_project(self):
        project = self.make_project()
        theirs = self.make_project(user=self.other, name="Theirs")
        Conversation.active_objects.create(
            user=self.user, conversation_id="in-project", project=project
        )
        Conversation.active_objects.create(user=self.user, conversation_id="loose")
        Conversation.active_objects.create(
            user=self.other, conversation_id="their-chat", project=theirs
        )

        mine = self.client.get(CONVERSATIONS_URL, {"project": project.id})
        other = self.client.get(CONVERSATIONS_URL, {"project": theirs.id})
        garbage = self.client.get(CONVERSATIONS_URL, {"project": "abc"})

        self.assertEqual(
            [row["conversation_id"] for row in mine.data["results"]], ["in-project"]
        )
        self.assertEqual(other.data["results"], [])
        self.assertEqual(garbage.data["results"], [])

    def test_project_list_counts_live_chats(self):
        project = self.make_project()
        for suffix in ("a", "b"):
            Conversation.active_objects.create(
                user=self.user, conversation_id=f"count-{suffix}", project=project
            )

        response = self.client.get(PROJECTS_URL)

        self.assertEqual(response.data[0]["conversation_count"], 2)

    def test_clone_stays_in_project_but_cross_user_fork_does_not(self):
        project = self.make_project()
        conversation = Conversation.active_objects.create(
            user=self.user, conversation_id="clone-me", project=project
        )

        clone = conversation.clone()
        fork = conversation.clone(user=self.other)

        self.assertEqual(clone.project_id, project.id)
        self.assertIsNone(fork.project_id)


class ProjectDeletionTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project()
        self.conversation = Conversation.active_objects.create(
            user=self.user, conversation_id="in-project", project=self.project
        )
        self.url = f"{PROJECTS_URL}{self.project.id}/"

    def test_default_delete_returns_chats_to_the_main_list(self):
        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(PersonalProject.objects.filter(pk=self.project.pk).exists())
        self.conversation.refresh_from_db()
        self.assertIsNone(self.conversation.project_id)

    def test_delete_with_conversations_removes_the_chats(self):
        response = self.client.delete(f"{self.url}?delete_conversations=true")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            Conversation.active_objects.filter(pk=self.conversation.pk).exists()
        )


class ProjectDefaultsTests(ProjectTestCase):
    def test_new_chat_starts_with_project_prompt_model_and_toggles(self):
        prompt = Prompt.active_objects.create(
            user=self.user, title="Reviewer", content="Review like NSF."
        )
        model = LLM.objects.create(
            name="Project Test Model",
            identifier="project-test-model",
            provider="openai",
        )
        project = self.make_project(
            prompt=prompt,
            default_model=model,
            web_search_enabled=True,
            artifacts_enabled=True,
            memory_enabled=True,
        )

        response = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )

        conversation = Conversation.active_objects.get(
            conversation_id=response.data["conversation_id"]
        )
        self.assertEqual(conversation.prompt_id, prompt.id)
        self.assertEqual(conversation.selected_model_id, model.id)
        self.assertTrue(conversation.web_search_enabled)
        self.assertTrue(conversation.artifacts_enabled)
        self.assertTrue(conversation.memory_enabled)

    def _litellm_key(self, user):
        return LiteLLMKey.objects.create(
            label="course gateway",
            base_url="https://gateway.example/v1",
            api_key="key",
            source=LiteLLMKeySourceChoice.USER,
            owner_user=user,
            created_by=user,
        )

    def test_new_chat_starts_on_the_projects_litellm_model(self):
        key = self._litellm_key(self.user)
        ref = f"litellm:{key.pk}:gemini/gemini-3.8-flash"
        project = self.make_project()

        saved = self.client.patch(
            f"{PROJECTS_URL}{project.id}/", {"defaultModelRef": ref}, format="json"
        )
        chat = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )

        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.data["default_model_ref"], ref)
        self.assertEqual(chat.data["selected_model_ref"], ref)

    def test_project_rejects_another_users_litellm_key(self):
        key = self._litellm_key(self.other)
        project = self.make_project()

        response = self.client.patch(
            f"{PROJECTS_URL}{project.id}/",
            {"defaultModelRef": f"litellm:{key.pk}:gpt-6"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        project.refresh_from_db()
        self.assertIsNone(project.default_litellm_key_id)

    def test_project_prompt_overrides_the_users_default_prompt(self):
        default = Prompt.active_objects.create(
            user=self.user, title="Default", content="Be brief."
        )
        self.user.default_prompt = default
        self.user.save(update_fields=["default_prompt"])
        project_prompt = Prompt.active_objects.create(
            user=self.user, title="Project", content="Be thorough."
        )
        project = self.make_project(prompt=project_prompt)

        in_project = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )
        outside = self.client.post(CONVERSATIONS_URL, {}, format="json")

        self.assertEqual(in_project.data["prompt"]["id"], project_prompt.id)
        self.assertEqual(outside.data["prompt"]["id"], default.id)

    def test_project_without_prompt_keeps_the_users_default(self):
        default = Prompt.active_objects.create(
            user=self.user, title="Default", content="Be brief."
        )
        self.user.default_prompt = default
        self.user.save(update_fields=["default_prompt"])
        project = self.make_project()

        response = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )

        self.assertEqual(response.data["prompt"]["id"], default.id)

    def test_prompt_and_workflows_must_belong_to_the_user(self):
        project = self.make_project()
        theirs = Prompt.active_objects.create(
            user=self.other, title="Theirs", content="x"
        )
        own_workflow = Workflow.objects.create(user=self.user)
        ensemble = Workflow.objects.create(user=self.user, kind=WorkflowKind.ENSEMBLE)
        url = f"{PROJECTS_URL}{project.id}/"

        bad_prompt = self.client.patch(url, {"prompt": theirs.id}, format="json")
        bad_workflow = self.client.patch(
            url, {"workflow_ids": [ensemble.id]}, format="json"
        )
        pinned = self.client.patch(
            url, {"workflow_ids": [own_workflow.id]}, format="json"
        )

        self.assertEqual(bad_prompt.status_code, 400)
        self.assertEqual(bad_workflow.status_code, 400)
        self.assertEqual(pinned.data["workflow_ids"], [own_workflow.id])


class ProjectInstructionsTests(ProjectTestCase):
    def url(self, project):
        return f"{PROJECTS_URL}{project.id}/"

    def test_writing_instructions_creates_a_library_prompt(self):
        project = self.make_project(name="Grant")

        response = self.client.patch(
            self.url(project), {"instructions": "Cite the RFP."}, format="json"
        )

        prompt = Prompt.active_objects.get(pk=response.data["prompt"])
        self.assertEqual(prompt.user, self.user)
        self.assertEqual(prompt.title, "Grant instructions")
        self.assertEqual(response.data["instructions"], "Cite the RFP.")

    def test_editing_instructions_versions_the_linked_prompt(self):
        prompt = Prompt.active_objects.create(
            user=self.user, title="Reviewer", content="Be strict."
        )
        self.user.default_prompt = prompt
        self.user.save(update_fields=["default_prompt"])
        project = self.make_project(prompt=prompt)

        response = self.client.patch(
            self.url(project), {"instructions": "Be strict and kind."}, format="json"
        )

        new_prompt = Prompt.active_objects.get(pk=response.data["prompt"])
        self.assertEqual(new_prompt.parent_id, prompt.id)
        self.assertEqual(new_prompt.version, prompt.version + 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.default_prompt_id, new_prompt.id)

    def test_unchanged_instructions_keep_the_same_prompt(self):
        prompt = Prompt.active_objects.create(
            user=self.user, title="Reviewer", content="Be strict."
        )
        project = self.make_project(prompt=prompt)

        response = self.client.patch(
            self.url(project), {"instructions": " Be strict. "}, format="json"
        )

        self.assertEqual(response.data["prompt"], prompt.id)
        self.assertEqual(Prompt.active_objects.filter(user=self.user).count(), 1)

    def test_clearing_instructions_unlinks_the_prompt(self):
        prompt = Prompt.active_objects.create(
            user=self.user, title="Reviewer", content="Be strict."
        )
        project = self.make_project(prompt=prompt)

        response = self.client.patch(
            self.url(project), {"instructions": ""}, format="json"
        )

        self.assertIsNone(response.data["prompt"])
        self.assertTrue(Prompt.active_objects.filter(pk=prompt.pk).exists())

    def test_icon_must_be_a_known_key(self):
        project = self.make_project()

        rejected = self.client.patch(
            self.url(project), {"icon": "rocket"}, format="json"
        )
        accepted = self.client.patch(
            self.url(project), {"icon": "flask"}, format="json"
        )

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.data["icon"], "flask")


class ProjectMemoryScopeTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.make_project()
        inside = Conversation.active_objects.create(
            user=self.user, conversation_id="memory-in", project=self.project
        )
        outside = Conversation.active_objects.create(
            user=self.user, conversation_id="memory-out"
        )
        MemoryRecord.objects.create(
            user=self.user,
            kind="fact",
            key="grant:format",
            text="Grant drafts follow NSF formatting.",
            source_conversation=inside,
        )
        MemoryRecord.objects.create(
            user=self.user,
            kind="fact",
            key="thesis:format",
            text="Thesis drafts follow APA formatting.",
            source_conversation=outside,
        )

    def keys(self, source_project_id):
        return {
            candidate.record.key
            for candidate in shortlist(
                self.user, "formatting", source_project_id=source_project_id
            )
        }

    def test_project_scope_only_recalls_memories_from_its_chats(self):
        self.assertEqual(self.keys(self.project.id), {"grant:format"})

    def test_unscoped_recall_sees_every_memory(self):
        self.assertEqual(self.keys(None), {"grant:format", "thesis:format"})

    def test_scope_resolves_only_for_project_scoped_projects(self):
        self.assertIsNone(memory_scope_project_id(self.project.id))
        self.assertIsNone(memory_scope_project_id(None))

        self.project.memory_scope = ProjectMemoryScope.PROJECT
        self.project.save(update_fields=["memory_scope"])

        self.assertEqual(memory_scope_project_id(self.project.id), self.project.id)


TOO_LARGE_TEXT = " word" * (DEFAULT_MAX_INPUT_TOKENS + 1)


class ProjectSourceModeTests(ProjectTestCase):
    def start_chat(self, project):
        response = self.client.post(
            CONVERSATIONS_URL, {"project": project.id}, format="json"
        )
        return Conversation.active_objects.get(
            conversation_id=response.data["conversation_id"]
        )

    def test_full_files_project_starts_chats_reading_files_in_full(self):
        direct = self.make_file(self.user, "memo.pdf", text="short memo")
        in_folder = self.make_file(self.user, "notes.pdf", text="short notes")
        folder = Folder.objects.create(user=self.user, name="Notes")
        folder.files.add(in_folder)
        project = self.make_project(source_mode=ProjectSourceMode.FULL)
        project.files.add(direct)
        project.folders.add(folder)

        conversation = self.start_chat(project)

        self.assertEqual(
            sorted(conversation.selected_file_ids), sorted([direct.id, in_folder.id])
        )
        self.assertEqual(conversation.selected_embedding_ids, [])

    def test_search_project_starts_chats_searching_files(self):
        file = self.make_file(self.user, "memo.pdf", text="short memo")
        project = self.make_project()
        project.files.add(file)

        conversation = self.start_chat(project)

        self.assertEqual(conversation.selected_embedding_ids, [file.id])
        self.assertEqual(conversation.selected_file_ids, [])

    def test_search_project_reads_unindexed_files_in_full(self):
        indexed = self.make_file(self.user, "memo.pdf", text="short memo")
        dropped = self.make_file(self.user, "notes.txt", text="dropped notes")
        dropped.status = FileStatus.STORED
        dropped.save(update_fields=["status"])
        project = self.make_project()
        project.files.add(indexed, dropped)

        conversation = self.start_chat(project)

        self.assertEqual(conversation.selected_embedding_ids, [indexed.id])
        self.assertEqual(conversation.selected_file_ids, [dropped.id])

    def test_full_files_falls_back_to_search_once_folders_grow_too_large(self):
        folder = Folder.objects.create(user=self.user, name="Archive")
        folder.files.add(self.make_file(self.user, "small.pdf", text="small"))
        project = self.make_project(source_mode=ProjectSourceMode.FULL)
        project.folders.add(folder)
        grown = self.make_file(self.user, "huge.pdf", text=TOO_LARGE_TEXT)
        folder.files.add(grown)

        conversation = self.start_chat(project)

        self.assertEqual(conversation.selected_file_ids, [])
        self.assertIn(grown.id, conversation.selected_embedding_ids)

    def test_full_files_mode_is_rejected_for_sources_over_the_limit(self):
        project = self.make_project()
        huge = self.make_file(self.user, "huge.pdf", text=TOO_LARGE_TEXT)
        small = self.make_file(self.user, "small.pdf", text="small")
        url = f"{PROJECTS_URL}{project.id}/"

        rejected = self.client.patch(
            url, {"file_ids": [huge.id], "source_mode": "full"}, format="json"
        )
        accepted = self.client.patch(
            url, {"file_ids": [small.id], "source_mode": "full"}, format="json"
        )

        self.assertEqual(rejected.status_code, 400)
        self.assertIn("source_mode", rejected.data)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.data["source_mode"], "full")

    def test_adding_a_large_file_to_a_full_files_project_is_accepted(self):
        project = self.make_project(source_mode=ProjectSourceMode.FULL)
        huge = self.make_file(self.user, "huge.pdf", text=TOO_LARGE_TEXT)

        response = self.client.patch(
            f"{PROJECTS_URL}{project.id}/", {"file_ids": [huge.id]}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["source_mode"], "full")
        self.assertEqual(response.data["file_ids"], [huge.id])

    def test_source_size_counts_files_and_folder_files_once(self):
        shared = self.make_file(self.user, "a.pdf", text="a" * 400)
        only_folder = self.make_file(self.user, "b.pdf", text="b" * 400)
        folder = Folder.objects.create(user=self.user, name="Both")
        folder.files.add(shared, only_folder)

        response = self.client.post(
            f"{PROJECTS_URL}source-size/",
            {"file_ids": [shared.id], "folder_ids": [folder.id], "model_ref": None},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["file_count"], 2)
        self.assertEqual(
            response.data["estimated_tokens"],
            count_tokens(shared.extracted_text)
            + count_tokens(only_folder.extracted_text),
        )
        self.assertEqual(response.data["token_limit"], 200_000)
        self.assertTrue(response.data["fits_full_files"])

    def test_source_size_uses_the_chosen_models_window(self):
        large = self.make_file(self.user, "draft.pdf", text=TOO_LARGE_TEXT)
        llm = LLM.objects.create(
            name="Long",
            identifier="long-context",
            provider="claude",
            max_input_tokens=1_000_000,
        )

        response = self.client.post(
            f"{PROJECTS_URL}source-size/",
            {"file_ids": [large.id], "model_ref": str(llm.id)},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["token_limit"], 1_000_000)
        self.assertTrue(response.data["fits_full_files"])

    def test_source_size_rejects_another_users_files(self):
        theirs = self.make_file(self.other, "theirs.pdf", text="secret")
        mine = self.make_file(self.user, "mine.pdf", text="mine")
        url = f"{PROJECTS_URL}source-size/"

        rejected = self.client.post(url, {"file_ids": [theirs.id]}, format="json")
        accepted = self.client.post(url, {"file_ids": [mine.id]}, format="json")

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
