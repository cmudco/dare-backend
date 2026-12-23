"""Sharing a project and copying it into another account."""

import shutil
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from billing.constants import LiteLLMKeySourceChoice
from billing.models import LiteLLMKey
from conversations.models import LLM
from files.constants import FileStatus
from files.models import File, Folder
from projects.constants import ProjectSourceMode
from projects.models import PersonalProject
from prompts.models import Prompt
from users.models import AccessCodeGroup
from workflows.models import Workflow

PROJECTS_URL = "/api/projects/"
SHARING_URL = "/api/sharing/"
TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix="project-clone-tests-")


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ProjectCloneTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.addClassCleanup(shutil.rmtree, TEST_MEDIA_ROOT, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.faculty = users.create_user(email="clone-faculty@example.com", password="x")
        cls.student = users.create_user(email="clone-student@example.com", password="x")
        cls.prompt = Prompt.active_objects.create(
            user=cls.faculty, title="Tutor", content="Explain the codebook."
        )
        cls.model = LLM.objects.create(
            name="Clone Test Model", identifier="clone-test-model", provider="claude"
        )
        cls.project = PersonalProject.objects.create(
            user=cls.faculty,
            name="Stats assignment",
            description="Codebook and tutor prompt",
            prompt=cls.prompt,
            default_model=cls.model,
            source_mode=ProjectSourceMode.FULL,
            web_search_enabled=True,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.student)
        enqueue = patch("core.services.file_upload_service.enqueue")
        self.enqueue = enqueue.start()
        self.enqueue.return_value.id = "job-1"
        self.addCleanup(enqueue.stop)

    def make_document(self, name="codebook.txt", content=b"age: years"):
        document = File(user=self.faculty, name=name, file_type="text/plain")
        document.file.save(name, ContentFile(content), save=False)
        document.save()
        return document

    def share(self, **target):
        client = APIClient()
        client.force_authenticate(self.faculty)
        payload = {"contentType": "project", "objectId": str(self.project.id)}
        if target:
            return client.post(
                SHARING_URL, {**payload, "emails": [self.student.email]}, format="json"
            )
        return client.post(f"{SHARING_URL}share-with-group/", payload, format="json")

    def clone(self):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f"{PROJECTS_URL}{self.project.id}/clone/")

    def test_shared_project_is_listed_for_the_recipient(self):
        self.share(individual=True)

        rows = self.client.get(f"{SHARING_URL}shared-with-me/?type=project").data
        self.assertEqual(
            [
                (row["entity_title"], row["entity_description"])
                for row in rows["results"]
            ],
            [("Stats assignment", "Codebook and tutor prompt")],
        )

    def test_without_a_share_the_project_is_404(self):
        self.assertEqual(self.clone().status_code, 404)
        self.assertFalse(PersonalProject.objects.filter(user=self.student).exists())

    def test_revoked_share_no_longer_allows_a_copy(self):
        share_id = self.share(individual=True).data["shared"][0]["id"]
        owner = APIClient()
        owner.force_authenticate(self.faculty)
        owner.delete(f"{SHARING_URL}{share_id}/")

        self.assertEqual(self.clone().status_code, 404)

    def test_recipient_gets_an_independent_copy(self):
        direct = self.make_document()
        in_folder = self.make_document("notes.txt", b"week one")
        folder = Folder.objects.create(user=self.faculty, name="Readings")
        folder.files.add(in_folder)
        self.project.files.add(direct)
        self.project.folders.add(folder)
        self.share(individual=True)

        response = self.clone()

        self.assertEqual(response.status_code, 201)
        copy = PersonalProject.objects.get(pk=response.data["id"])
        self.assertEqual(copy.user, self.student)
        self.assertEqual(copy.forked_from_user, self.faculty)
        self.assertEqual(copy.name, "Stats assignment")
        self.assertEqual(copy.default_model, self.model)
        self.assertEqual(copy.source_mode, ProjectSourceMode.FULL)
        self.assertTrue(copy.web_search_enabled)
        self.assertEqual(copy.prompt.user, self.student)
        self.assertEqual(copy.prompt.content, "Explain the codebook.")
        self.assertNotEqual(copy.prompt_id, self.prompt.id)
        self.assertFalse(copy.folders.exists())

        copied = list(copy.files.order_by("source_file_id"))
        self.assertEqual([f.source_file for f in copied], [direct, in_folder])
        for document in copied:
            self.assertEqual(document.user, self.student)
            self.assertEqual(document.status, FileStatus.PROCESSING)
            self.assertEqual(document.job_id, "job-1")
        with copied[0].file.open("rb") as stored:
            self.assertEqual(stored.read(), b"age: years")
        self.assertNotEqual(copied[0].file.name, direct.file.name)
        self.assertEqual(self.enqueue.call_count, 2)

    def test_group_share_allows_a_copy(self):
        group = AccessCodeGroup.objects.create(access_code="STATS-36", max_capacity=60)
        users = get_user_model().objects
        users.filter(pk__in=[self.faculty.pk, self.student.pk]).update(
            access_code_group=group
        )
        self.faculty.refresh_from_db()
        self.student.refresh_from_db()
        self.assertEqual(self.share().status_code, 201)

        self.assertEqual(self.clone().status_code, 201)

    def test_owners_litellm_key_is_not_copied(self):
        key = LiteLLMKey.objects.create(
            label="faculty gateway",
            base_url="https://gateway.example/v1",
            api_key="key",
            source=LiteLLMKeySourceChoice.USER,
            owner_user=self.faculty,
            created_by=self.faculty,
        )
        PersonalProject.objects.filter(pk=self.project.pk).update(
            default_model=None,
            default_litellm_key=key,
            default_litellm_model_name="gateway-model",
        )
        self.share(individual=True)

        response = self.clone()

        copy = PersonalProject.objects.get(pk=response.data["id"])
        self.assertIsNone(copy.default_litellm_key)
        self.assertEqual(copy.default_litellm_model_name, "")
        self.assertIsNone(response.data["default_model_ref"])

    def test_a_copy_of_someone_elses_project_cannot_be_shared_again(self):
        self.share(individual=True)
        copy_id = self.clone().data["id"]

        response = self.client.post(
            SHARING_URL,
            {
                "contentType": "project",
                "objectId": str(copy_id),
                "emails": [self.faculty.email],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error_code"], "forwarded_share_not_allowed")

    def test_published_project_can_be_found_and_copied_by_anyone(self):
        owner = APIClient()
        owner.force_authenticate(self.faculty)
        url = f"{PROJECTS_URL}{self.project.id}/"
        owner.patch(url, {"is_published": True}, format="json")

        listed = self.client.get(f"{PROJECTS_URL}published/").data
        self.assertEqual(
            [(row["name"], row["owner_email"]) for row in listed],
            [("Stats assignment", self.faculty.email)],
        )
        self.assertEqual(owner.get(f"{PROJECTS_URL}published/").data, [])
        self.assertEqual(self.clone().status_code, 201)

        owner.patch(url, {"is_published": False}, format="json")
        self.assertEqual(self.client.get(f"{PROJECTS_URL}published/").data, [])
        self.assertEqual(self.clone().status_code, 404)

    def test_a_copy_of_someone_elses_project_cannot_be_published(self):
        self.share(individual=True)
        copy_id = self.clone().data["id"]

        response = self.client.patch(
            f"{PROJECTS_URL}{copy_id}/", {"is_published": True}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("is_published", response.data)

    def test_duplicating_a_received_copy_keeps_who_it_came_from(self):
        workflow = Workflow.objects.create(user=self.faculty)
        self.project.workflows.add(workflow)
        self.share(individual=True)
        copy_id = self.clone().data["id"]
        for _ in range(2):
            copy_id = self.client.post(f"{PROJECTS_URL}{copy_id}/clone/").data["id"]

        copy = PersonalProject.objects.get(pk=copy_id)
        self.assertEqual(copy.user, self.student)
        self.assertEqual(copy.forked_from_user, self.faculty)
        self.assertEqual(copy.prompt.forked_from_user, self.faculty)
        self.assertEqual(copy.workflows.get().forked_from_user, self.faculty)
        response = self.client.patch(
            f"{PROJECTS_URL}{copy_id}/", {"is_published": True}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_owner_duplicate_keeps_their_own_sources(self):
        document = self.make_document()
        self.project.files.add(document)
        self.client.force_authenticate(self.faculty)

        response = self.clone()

        copy = PersonalProject.objects.get(pk=response.data["id"])
        self.assertEqual(copy.name, "Stats assignment (copy)")
        self.assertIsNone(copy.forked_from_user)
        self.assertEqual(list(copy.files.all()), [document])
        self.enqueue.assert_not_called()

    def test_deleting_the_project_withdraws_its_shares(self):
        self.share(individual=True)
        owner = APIClient()
        owner.force_authenticate(self.faculty)
        owner.delete(f"{PROJECTS_URL}{self.project.id}/")

        rows = self.client.get(f"{SHARING_URL}shared-with-me/?type=project").data
        self.assertEqual(rows["results"], [])
