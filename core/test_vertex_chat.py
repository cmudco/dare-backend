import importlib
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
from asgiref.sync import async_to_sync
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase

from config import env
from conversations.constants import Provider
from conversations.models import ProviderAPIKey
from core.services.api_key_service import get_provider_api_key_sync
from core.services.claude_service import ClaudeService
from core.services.gemini_service import GeminiService
from core.services.llm_service import LLMService
from core.test_embedding_client import reload_env
from mcp.services.web_fetch import SearchError, web_search

VERTEX = dict(
    VERTEX_PROVIDERS=["claude", "gemini"],
    GOOGLE_CLOUD_PROJECT="city-project",
    GOOGLE_CLOUD_LOCATION="us-east4",
    VERTEX_CHAT_LOCATION="global",
    GOOGLE_APPLICATION_CREDENTIALS="",
)


def llm(provider, identifier):
    return SimpleNamespace(
        provider=provider,
        identifier=identifier,
        is_reasoning=False,
        family=None,
        supports_temperature=None,
        supports_effort=None,
        supports_adaptive_thinking=None,
    )


class VertexSettingsTests(SimpleTestCase):
    def tearDown(self):
        importlib.reload(env)

    def test_chat_providers_parse_with_the_global_claude_endpoint(self):
        settings = reload_env(
            VERTEX_PROVIDERS="claude,gemini", GOOGLE_CLOUD_PROJECT="city-project"
        )

        self.assertEqual(settings.VERTEX_PROVIDERS, ["claude", "gemini"])
        self.assertEqual(settings.VERTEX_CHAT_LOCATION, "global")

    def test_chat_on_vertex_without_a_project_fails_at_boot(self):
        with self.assertRaises(ImproperlyConfigured):
            reload_env(VERTEX_PROVIDERS="claude")

    def test_an_unknown_chat_provider_fails_at_boot(self):
        with self.assertRaises(ImproperlyConfigured):
            reload_env(VERTEX_PROVIDERS="openai", GOOGLE_CLOUD_PROJECT="p")


class VertexKeyResolutionTests(TestCase):
    def test_a_vertex_provider_needs_no_key_even_with_one_stored(self):
        ProviderAPIKey.active_objects.create(
            provider=Provider.CLAUDE.value, api_key="sk-x"
        )

        with patch.multiple(env, **VERTEX):
            self.assertIsNone(get_provider_api_key_sync(Provider.CLAUDE.value))
            self.assertIsNone(get_provider_api_key_sync(Provider.GEMINI.value))

    def test_other_providers_still_resolve_their_keys(self):
        with patch.multiple(env, **VERTEX, OPENAI_API_KEY="sk-openai"):
            self.assertEqual(
                get_provider_api_key_sync(Provider.OPENAI.value), "sk-openai"
            )


class VertexClientTests(SimpleTestCase):
    def test_platform_claude_calls_vertex_with_the_project_and_region(self):
        with patch.multiple(env, **VERTEX):
            client = ClaudeService(llm("claude", "claude-sonnet-5-5"), None).client

        self.assertIsInstance(client, anthropic.AsyncAnthropicVertex)
        self.assertEqual(client.project_id, "city-project")
        self.assertEqual(client.region, "global")

    def test_a_users_own_claude_key_still_goes_to_anthropic(self):
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(llm("claude", "claude-sonnet-5-5"), "sk-own")

        self.assertTrue(service.supports_web_fetch)
        self.assertNotIsInstance(service.client, anthropic.AsyncAnthropicVertex)

    @patch("core.helpers.vertex.genai.Client")
    def test_platform_gemini_calls_vertex_on_the_chat_endpoint(self, client_cls):
        with patch.multiple(env, **VERTEX):
            GeminiService(llm("gemini", "gemini-4-pro"), None).client

        client_cls.assert_called_once_with(
            vertexai=True, project="city-project", location="global", credentials=None
        )


class VertexSandboxTests(SimpleTestCase):
    def test_claude_on_vertex_gets_no_code_sandbox(self):
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(llm("claude", "claude-sonnet-5-5"), None)

        self.assertIsNone(
            async_to_sync(LLMService._sandbox_scope)(SimpleNamespace(), service)
        )


class VertexClaudeModelTests(SimpleTestCase):
    def test_older_dated_models_take_the_vertex_at_form(self):
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(llm("claude", "claude-haiku-4-5-20251001"), None)

        self.assertEqual(service.model, "claude-haiku-4-5@20251001")

    def test_current_models_keep_their_id(self):
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(llm("claude", "claude-opus-5-5"), None)

        self.assertEqual(service.model, "claude-opus-5-5")

    def test_a_users_own_key_keeps_the_anthropic_id(self):
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(llm("claude", "claude-haiku-4-5-20251001"), "sk")

        self.assertEqual(service.model, "claude-haiku-4-5-20251001")


class VertexWebToolTests(SimpleTestCase):
    def request(self):
        return SimpleNamespace(
            requires_web_search=lambda: True, requires_web_fetch=lambda: True
        )

    def tool_types(self, api_key):
        model = llm("claude", "claude-sonnet-5-5")
        with patch.multiple(env, **VERTEX):
            service = ClaudeService(model, api_key)
        tools = LLMService.__new__(LLMService)._append_web_tools(
            self.request(), model, [], service
        )
        return [tool["type"] for tool in tools]

    def test_claude_on_vertex_searches_but_does_not_fetch(self):
        self.assertEqual(self.tool_types(None), ["web_search_20250305"])

    def test_claude_with_its_own_key_still_fetches(self):
        self.assertIn("web_fetch_20250910", self.tool_types("sk"))


class VertexGatewaySearchTests(SimpleTestCase):
    @patch("core.helpers.vertex.claude_client")
    def test_gateway_search_runs_on_vertex_without_a_claude_key(self, client):
        result = {
            "type": "web_search_tool_result",
            "content": [
                {
                    "type": "web_search_result",
                    "url": "https://pittsburghpa.gov/311",
                    "title": "Pittsburgh 311",
                }
            ],
        }
        client.return_value.messages.create.return_value = SimpleNamespace(
            content=[result]
        )

        with patch.multiple(env, **VERTEX, CLAUDE_API_KEY=""):
            links = web_search("pittsburgh 311 response times")

        call = client.return_value.messages.create.call_args.kwargs
        self.assertEqual(call["model"], "claude-haiku-4-5@20251001")
        self.assertIn("https://pittsburghpa.gov/311", links)

    @patch("core.helpers.vertex.claude_client")
    def test_a_vertex_api_error_becomes_a_search_error(self, client):
        client.return_value.messages.create.side_effect = anthropic.APIConnectionError(
            request=None
        )

        with patch.multiple(env, **VERTEX), self.assertRaises(SearchError):
            web_search("pittsburgh 311 response times")
