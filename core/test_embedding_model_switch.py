from types import SimpleNamespace
from unittest.mock import patch

import openai
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from config import env
from core.helpers.embeddings import EmbeddingClient
from core.models import PlatformSettings
from core.services.embedding_settings import active_embedding
from core.services.embedding_switch import (
    EmbeddingModelUnusable,
    switch_embedding_model,
    usable_dimensions,
)
from files.constants import FileStatus
from files.models import File
from files.tasks import reembed_all_files


class FakeOpenAI:
    """Embeds at the requested size up to the model's native size."""

    native = {"text-embedding-3-small": 1536, "text-embedding-3-large": 3072}

    def __init__(self, **kwargs):
        self.base_url = kwargs.get("base_url")
        self.embeddings = SimpleNamespace(create=self.create)
        self.models = SimpleNamespace(
            list=lambda: [
                SimpleNamespace(id=name)
                for name in (
                    "gpt-6",
                    "text-embedding-3-large",
                    "text-embedding-3-small",
                )
            ]
        )

    def create(self, model, input, dimensions=None):
        native = self.native[model]
        if dimensions and dimensions > native:
            raise openai.BadRequestError(
                "dimensions too large",
                response=SimpleNamespace(request=None, status_code=400, headers={}),
                body=None,
            )
        return SimpleNamespace(
            data=[
                SimpleNamespace(embedding=[0.1] * (dimensions or native)) for _ in input
            ]
        )


@patch("core.helpers.embeddings.OpenAI", FakeOpenAI)
@patch.multiple(
    env,
    EMBEDDING_PROVIDER="openai",
    EMBEDDING_BASE_URL=None,
    EMBEDDING_API_KEY="sk",
    EMBEDDING_MODEL="text-embedding-3-large",
    EMBEDDING_DIMENSIONS=3072,
)
class EmbeddingModelSwitchTests(TestCase):
    def test_the_environment_decides_until_an_admin_picks_a_model(self):
        embedding = active_embedding()

        self.assertEqual(embedding.model, "text-embedding-3-large")
        self.assertEqual(embedding.dimensions, 3072)
        self.assertEqual(embedding.collection, "Document")

    def test_a_picked_model_gets_its_own_collection(self):
        with self.captureOnCommitCallbacks():
            switch_embedding_model("text-embedding-3-small", 1536)

        embedding = active_embedding()
        self.assertEqual(embedding.model, "text-embedding-3-small")
        self.assertEqual(embedding.collection, "Document_text_embedding_3_small_1536")

    def test_queries_embed_with_the_new_model_without_a_restart(self):
        client = EmbeddingClient()
        self.assertEqual(len(client.create_embeddings("311 calls")), 3072)

        with self.captureOnCommitCallbacks():
            switch_embedding_model("text-embedding-3-small", 1536)

        self.assertEqual(len(client.create_embeddings("311 calls")), 1536)

    def test_clearing_the_pick_returns_to_the_environment_model(self):
        with self.captureOnCommitCallbacks():
            switch_embedding_model("text-embedding-3-small", 1536)
            switch_embedding_model("", None)

        self.assertEqual(active_embedding().collection, "Document")

    def test_a_smaller_model_keeps_its_native_size(self):
        self.assertEqual(usable_dimensions("text-embedding-3-small"), 1536)
        self.assertEqual(usable_dimensions("text-embedding-3-large"), 3072)

    def test_a_model_that_cannot_embed_is_refused(self):
        with patch.object(
            FakeOpenAI,
            "create",
            side_effect=openai.APIConnectionError(request=None),
        ), self.assertRaises(EmbeddingModelUnusable):
            usable_dimensions("gpt-6")

    def test_openai_lists_only_its_embedding_models(self):
        self.assertEqual(
            EmbeddingClient().served_models(),
            ["text-embedding-3-large", "text-embedding-3-small"],
        )

    def test_a_gateway_lists_everything_it_serves(self):
        client = EmbeddingClient(base_url="http://litellm:4000/v1")

        self.assertEqual(
            client.served_models(),
            ["gpt-6", "text-embedding-3-large", "text-embedding-3-small"],
        )

    def test_switching_re_embeds_every_processed_document(self):
        user = get_user_model().objects.create(email="planner@pittsburgh.test")
        processed = File.active_objects.create(
            user=user, name="311.pdf", status=FileStatus.PROCESSED
        )
        File.active_objects.create(
            user=user, name="audio.mp3", status=FileStatus.PROCESSED, is_media=True
        )

        with patch(
            "files.tasks.reembed_all_files.delay"
        ) as queue, self.captureOnCommitCallbacks(execute=True):
            switch_embedding_model("text-embedding-3-small", 1536)
        queue.assert_called_once()

        with patch("files.tasks.refresh_file_embeddings.delay") as refresh:
            reembed_all_files()
        refresh.assert_called_once_with(
            processed.id, user.id, user.chunk_size, user.overlap_size
        )


@patch("core.helpers.embeddings.OpenAI", FakeOpenAI)
@patch.multiple(
    env,
    EMBEDDING_PROVIDER="openai",
    EMBEDDING_BASE_URL=None,
    EMBEDDING_API_KEY="sk",
    EMBEDDING_MODEL="text-embedding-3-large",
    EMBEDDING_DIMENSIONS=3072,
)
class EmbeddingAdminTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create(
            email="admin@pittsburgh.test", is_staff=True, is_superuser=True
        )
        self.client.force_login(admin)
        PlatformSettings.objects.create(pk=PlatformSettings.SINGLETON_ID)
        self.url = reverse(
            "admin:core_platformsettings_change", args=[PlatformSettings.SINGLETON_ID]
        )

    def test_the_picker_offers_the_providers_embedding_models(self):
        page = self.client.get(self.url).content.decode()

        self.assertIn("Environment default (text-embedding-3-large)", page)
        self.assertIn('value="text-embedding-3-small"', page)
        self.assertNotIn('value="gpt-6"', page)

    def test_changing_the_model_needs_confirmation(self):
        response = self.client.post(
            self.url, {"embedding_model": "text-embedding-3-small"}
        )

        self.assertContains(response, "re-embeds all 0 documents")
        self.assertEqual(active_embedding().model, "text-embedding-3-large")

    def test_a_confirmed_change_switches_and_re_embeds(self):
        with patch(
            "files.tasks.reembed_all_files.delay"
        ) as queue, self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                self.url,
                {"embedding_model": "text-embedding-3-small", "confirm_reembed": "on"},
            )

        embedding = active_embedding()
        self.assertEqual(embedding.model, "text-embedding-3-small")
        self.assertEqual(embedding.dimensions, 1536)
        queue.assert_called_once()
