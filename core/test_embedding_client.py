import importlib
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config import env
from core.helpers.embeddings import EmbeddingClient
from memory.services.embeddings import embed_texts

EMBEDDING_VARS = [
    "EMBEDDING_PROVIDER",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
    "VERTEX_CHAT_LOCATION",
    "VERTEX_PROVIDERS",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "MEMORY_EMBEDDING_MODEL",
]


def reload_env(**overrides):
    environ = {k: v for k, v in os.environ.items() if k not in EMBEDDING_VARS}
    environ.update(overrides)
    with patch.dict(os.environ, environ, clear=True), patch("environ.Env.read_env"):
        return importlib.reload(env)


class EmbeddingSettingsTests(SimpleTestCase):
    def tearDown(self):
        importlib.reload(env)

    def test_defaults_match_the_openai_behaviour(self):
        settings = reload_env(OPENAI_API_KEY="sk-openai")

        self.assertIsNone(settings.EMBEDDING_BASE_URL)
        self.assertEqual(settings.EMBEDDING_API_KEY, "sk-openai")
        self.assertEqual(settings.EMBEDDING_MODEL, "text-embedding-3-large")
        self.assertEqual(settings.EMBEDDING_DIMENSIONS, 3072)
        self.assertEqual(settings.MEMORY_EMBEDDING_MODEL, "text-embedding-3-small")

    def test_vertex_defaults_to_gemini_without_the_openai_key(self):
        settings = reload_env(
            EMBEDDING_PROVIDER="vertexai",
            GOOGLE_CLOUD_PROJECT="city-project",
            OPENAI_API_KEY="sk-openai",
        )

        self.assertEqual(settings.EMBEDDING_API_KEY, "")
        self.assertEqual(settings.EMBEDDING_MODEL, "gemini-embedding-001")
        self.assertEqual(settings.MEMORY_EMBEDDING_MODEL, "gemini-embedding-001")
        self.assertEqual(settings.GOOGLE_CLOUD_LOCATION, "us-central1")

    def test_vertex_without_a_project_fails_at_boot(self):
        with self.assertRaises(ImproperlyConfigured):
            reload_env(EMBEDDING_PROVIDER="vertexai")

    def test_an_unknown_provider_fails_at_boot(self):
        with self.assertRaises(ImproperlyConfigured):
            reload_env(EMBEDDING_PROVIDER="vertex")


class EmbeddingClientTests(SimpleTestCase):
    def response(self, *vectors):
        return SimpleNamespace(data=[SimpleNamespace(embedding=v) for v in vectors])

    @patch("core.helpers.embeddings.OpenAI")
    def test_a_custom_server_gets_no_dimensions_field(self, openai):
        openai.return_value.embeddings.create.return_value = self.response([0.1, 0.2])
        client = EmbeddingClient(
            base_url="http://localhost:11434/v1",
            api_key="local",
            model="nomic-embed-text",
            dimensions=768,
        )

        self.assertEqual(client.create_batch_embeddings(["a"]), [[0.1, 0.2]])
        openai.assert_called_once_with(
            api_key="local", base_url="http://localhost:11434/v1"
        )
        openai.return_value.embeddings.create.assert_called_once_with(
            model="nomic-embed-text", input=["a"]
        )

    @patch("core.helpers.embeddings.OpenAI")
    def test_openai_gets_the_dimensions_field(self, openai):
        openai.return_value.embeddings.create.return_value = self.response([0.1])
        client = EmbeddingClient(base_url=None, model="m", dimensions=1024)

        client.create_embeddings("a")

        openai.return_value.embeddings.create.assert_called_once_with(
            model="m", input=["a"], dimensions=1024
        )


class VertexEmbeddingClientTests(SimpleTestCase):
    def response(self, count):
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[float(i)]) for i in range(count)]
        )

    @patch("core.helpers.vertex.genai.Client")
    def test_requests_the_configured_dimensions_in_order(self, client_cls):
        embed = client_cls.return_value.models.embed_content
        embed.side_effect = lambda model, contents, config: self.response(len(contents))
        client = EmbeddingClient(
            provider="vertexai", model="gemini-embedding-001", dimensions=768
        )

        vectors = client.create_batch_embeddings(["a", "b"])

        self.assertEqual(vectors, [[0.0], [1.0]])
        call = embed.call_args.kwargs
        self.assertEqual(call["model"], "gemini-embedding-001")
        self.assertEqual(call["contents"], ["a", "b"])
        self.assertEqual(call["config"].output_dimensionality, 768)

    @patch("core.helpers.vertex.genai.Client")
    def test_splits_batches_at_the_vertex_request_caps(self, client_cls):
        embed = client_cls.return_value.models.embed_content
        embed.side_effect = lambda model, contents, config: self.response(len(contents))
        client = EmbeddingClient(provider="vertexai", model="m", dimensions=8)

        many_small = client.create_batch_embeddings(["x"] * 250)
        sizes = [len(c.kwargs["contents"]) for c in embed.call_args_list]
        self.assertEqual(len(many_small), 250)
        self.assertEqual(sizes, [100, 100, 50])

        embed.reset_mock()
        client.create_batch_embeddings(["y" * 40_000] * 3)
        sizes = [len(c.kwargs["contents"]) for c in embed.call_args_list]
        self.assertEqual(sizes, [1, 1, 1])

    @patch("core.helpers.vertex.service_account.Credentials")
    @patch("core.helpers.vertex.genai.Client")
    def test_authenticates_with_the_service_account_file(self, client_cls, creds):
        client_cls.return_value.models.embed_content.return_value = self.response(1)
        with patch.multiple(
            env,
            GOOGLE_APPLICATION_CREDENTIALS="/secrets/sa.json",
            GOOGLE_CLOUD_PROJECT="city-project",
            GOOGLE_CLOUD_LOCATION="us-east4",
        ):
            EmbeddingClient(
                provider="vertexai", model="m", dimensions=8
            ).create_embeddings("a")

        creds.from_service_account_file.assert_called_once_with(
            "/secrets/sa.json",
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        client_cls.assert_called_once_with(
            vertexai=True,
            project="city-project",
            location="us-east4",
            credentials=creds.from_service_account_file.return_value,
        )


class MemoryEmbeddingLengthTests(SimpleTestCase):
    @patch("memory.services.embeddings._get_client")
    def test_drops_vectors_that_do_not_fit_the_column(self, get_client):
        get_client.return_value = MagicMock(
            create_batch_embeddings=MagicMock(return_value=[[0.0] * 512, [0.0] * 768])
        )

        results = embed_texts(["fits", "too long"])

        self.assertEqual(len(results[0]), 512)
        self.assertIsNone(results[1])
