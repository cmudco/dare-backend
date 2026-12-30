from types import SimpleNamespace

from django.test import SimpleTestCase

from conversations.models import LLM
from conversations.services.llm_filter_service import _litellm_entry, _llm_entry
from core.services.custom_llm_service import CustomLLMService
from core.services.dtos import LLMDescriptor
from core.services.model_capabilities import ModelCapabilities
from core.services.model_identity import (
    GatewayWebSearch,
    gateway_web_search,
    keeps_prompt_by_mark,
    normalize_identifier,
    resolve_family,
    supports_tools,
    supports_vision,
)

# Identifiers observed on the LiteLLM proxy, paired with the identity each
# reduces to. Frozen so a normalizer change has to confront the real roster.
OBSERVED_ROSTER = (
    ("gpt-5.6-sol", "gpt-5.6"),
    ("wine-claude-opus-4-6", "claude-opus-4-6"),
    ("bedrock/us.anthropic.claude-opus-4-5-20251101-v1:0", "anthropic-claude-opus-4-5"),
    ("bedrock/us.deepseek.r1-v1:0", "deepseek-r1"),
    ("vertex_ai/gemini-3.1-flash-lite", "gemini-3.1-flash-lite"),
    (
        "bedrock/us.meta.llama4-scout-17b-instruct-v1:0",
        "meta-llama4-scout-17b-instruct",
    ),
    ("bedrock/qwen.qwen3-32b-v1:0", "qwen-qwen3-32b"),
    ("wine-gemini-embedding-001", "gemini-embedding-001"),
)


class NormalizeIdentifierTests(SimpleTestCase):
    def test_reduces_deployment_addresses_to_model_identities(self):
        for raw, expected in OBSERVED_ROSTER:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_identifier(raw), expected)

    def test_vendor_namespace_is_kept_when_it_carries_the_model_name(self):
        # "deepseek.r1" would reduce to a meaningless "r1" if the namespace
        # were dropped the way "anthropic.claude-..." can be.
        self.assertEqual(
            normalize_identifier("bedrock/us.deepseek.r1-v1:0"), "deepseek-r1"
        )


class KeepsPromptByMarkTests(SimpleTestCase):
    def test_only_the_models_that_take_a_mark(self):
        for identifier, expected in (
            ("gpt-5.6-luna", True),
            ("gpt-6-astra", True),
            ("gpt-6.1-terra", True),
            ("gpt-5.5", False),
            ("gpt-5.1-2025-11-13", False),
            ("gpt-4.1", False),
        ):
            with self.subTest(identifier=identifier):
                self.assertEqual(keeps_prompt_by_mark(identifier), expected)


class ResolveFamilyTests(SimpleTestCase):
    def test_reasoning_model_behind_a_proxy_resolves_despite_tier_suffix(self):
        family = resolve_family("gpt-5.6-sol")
        self.assertIsNotNone(family)
        self.assertTrue(family.is_reasoning)
        self.assertFalse(family.supports_temperature)
        self.assertFalse(family.supports_effort)

    def test_ordinary_chat_models_have_no_family(self):
        for identifier in (
            "gpt-4o",
            "wine-claude-haiku-4-5",
            "vertex_ai/gemini-2.5-pro",
        ):
            with self.subTest(identifier=identifier):
                self.assertIsNone(resolve_family(identifier))


class CapabilityResolutionTests(SimpleTestCase):
    def test_proxy_routed_reasoning_model_drops_temperature(self):
        # The reported failure: temperature=0.7 reached gpt-5.6 and 400'd.
        capabilities = ModelCapabilities.from_llm(
            SimpleNamespace(identifier="gpt-5.6-sol", provider="custom")
        )
        self.assertFalse(capabilities.supports_temperature)

    def test_current_generation_proxy_models_drop_temperature(self):
        # These reject any temperature but the default with a 400.
        for identifier in (
            "us.anthropic.claude-haiku-5-5",
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-fable-5-1",
            "gpt-6.1-sol",
            "gpt-6-luna",
        ):
            with self.subTest(identifier=identifier):
                capabilities = ModelCapabilities.from_llm(
                    SimpleNamespace(identifier=identifier, provider="custom")
                )
                self.assertFalse(capabilities.supports_temperature)

    def test_explicit_flag_outranks_the_family(self):
        capabilities = ModelCapabilities.from_llm(
            SimpleNamespace(
                identifier="gpt-5.6", provider="openai", supports_temperature=True
            )
        )
        self.assertTrue(capabilities.supports_temperature)

    def test_unfamilied_model_keeps_temperature(self):
        capabilities = ModelCapabilities.from_llm(
            SimpleNamespace(identifier="wine-llama3-70b-instruct", provider="custom")
        )
        self.assertTrue(capabilities.supports_temperature)


def proxy_service(model_name):
    """A CustomLLMService for a proxy-routed model, built the way dispatch does."""
    descriptor = LLMDescriptor.from_litellm(
        litellm_key=None, model_name=model_name, provider="custom"
    )
    handle = descriptor.to_dispatch_handle()
    handle.base_url = "https://proxy.example/v1"
    return CustomLLMService(llm=handle, api_key="test-key")


class ProxyParamShapeTests(SimpleTestCase):
    """The proxy transport speaks OpenAI; Anthropic-shaped params 400 there."""

    def test_effort_never_leaves_as_anthropic_output_config(self):
        # `output_config` is forwarded only by ClaudeService, via extra_body.
        # Reaching AsyncOpenAI.create() with it raises "unexpected keyword
        # argument 'output_config'".
        params = proxy_service(
            "us.anthropic.claude-sonnet-5"
        )._build_chat_completion_params(
            messages=[], max_tokens=1024, temperature=0.7, effort="high"
        )
        self.assertNotIn("output_config", params)
        self.assertEqual(params["reasoning_effort"], "high")

    def test_effort_capable_claude_drops_temperature(self):
        params = proxy_service(
            "us.anthropic.claude-opus-4-8"
        )._build_chat_completion_params(
            messages=[], max_tokens=1024, temperature=0.7, effort="high"
        )
        self.assertNotIn("temperature", params)

    def test_reasoning_model_renames_the_token_ceiling(self):
        params = proxy_service("gpt-5.6-sol")._build_chat_completion_params(
            messages=[], max_tokens=1024, temperature=0.7, effort="high"
        )
        self.assertEqual(params["max_completion_tokens"], 1024)
        self.assertNotIn("max_tokens", params)
        self.assertNotIn("temperature", params)
        # This family exposes no effort control, so a requested effort is
        # dropped rather than sent as a parameter the model didn't offer.
        self.assertNotIn("reasoning_effort", params)

    def test_ordinary_proxy_model_keeps_temperature_and_sends_no_effort(self):
        params = proxy_service(
            "wine-llama3-70b-instruct"
        )._build_chat_completion_params(
            messages=[], max_tokens=1024, temperature=0.7, effort="high"
        )
        self.assertEqual(params["temperature"], 0.7)
        self.assertNotIn("reasoning_effort", params)

    def test_unknown_params_are_dropped_before_reaching_the_client(self):
        # A shared helper injecting a provider-shaped key must not be able to
        # take the whole turn down with an unknown-keyword error.
        service = proxy_service("wine-llama3-70b-instruct")
        params = service._drop_unsupported(
            {"model": "m", "output_config": {"effort": "high"}}
        )
        self.assertEqual(params, {"model": "m"})


class GatewayWebSearchTests(SimpleTestCase):
    # Routes measured against the CMU gateway's roster.
    def test_each_gateway_model_gets_the_route_that_searches(self):
        cases = {
            "gpt-5.6-luna": GatewayWebSearch.RESPONSES,
            "bedrock_mantle/openai.gpt-5.6-luna": GatewayWebSearch.RESPONSES,
            "gemini/gemini-3.8-flash": GatewayWebSearch.CHAT_OPTIONS,
            "us.anthropic.claude-haiku-4-5-20251001-v1:0": None,
            "gemini/gemini-2.5-flash-image": None,
            "gpt-4o-transcribe": None,
        }
        for model, route in cases.items():
            with self.subTest(model=model):
                self.assertEqual(gateway_web_search(model), route)


class OutputLimitTests(SimpleTestCase):
    def test_a_gateway_model_that_writes_little_says_so(self):
        for name, limit in (
            ("gpt-3.5-turbo-0125", 4096),
            ("azure/gpt-35-turbo", 4096),
            ("gpt-4-turbo", 4096),
            ("gpt-4", 4096),
            ("azure/gpt-4-32k", 4096),
            ("gpt-4-1106-preview", 4096),
            ("wine-gpt-4-1", None),
            ("gpt-4-1-mini", None),
            ("bedrock/us.anthropic.claude-3-5-sonnet-20240620-v1:0", 4096),
            ("bedrock/us.amazon.nova-lite-v1:0", 10000),
            ("bedrock/us.meta.llama3-3-70b-instruct-v1:0", 4096),
            ("bedrock/qwen.qwen3-32b-v1:0", 8000),
            ("gpt-4.1", None),
            ("gpt-4o-mini", None),
            ("us.anthropic.claude-3-7-sonnet-20250219-v1:0", None),
            ("amazon.nova-2-lite-v1:0", None),
            ("groq/llama-3.3-70b-versatile", None),
            ("gpt-6.1-sol", None),
        ):
            with self.subTest(name=name):
                handle = LLMDescriptor.from_litellm(
                    litellm_key=None, model_name=name, provider="custom"
                ).to_dispatch_handle()
                self.assertEqual(handle.max_output_tokens, limit)


class SupportsToolsTests(SimpleTestCase):
    WITHOUT = (
        "bedrock/us.deepseek.r1-v1:0",
        "wine-llama3-70b-instruct",
        "us.meta.llama3-1-8b-instruct-v1:0",
        "bedrock/us.meta.llama3-2-1b-instruct-v1:0",
        "bedrock/us.meta.llama4-scout-17b-instruct-v1:0",
        "bedrock/mistral.mistral-7b-instruct-v0:2",
        "bedrock/mistral.mixtral-8x7b-instruct-v0:1",
        "perplexity/sonar-pro",
    )
    WITH = (
        "gpt-6.1-sol",
        "wine-claude-opus-4-6",
        "vertex_ai/gemini-3.1-flash-lite",
        "bedrock/qwen.qwen3-32b-v1:0",
        "bedrock/us.meta.llama3-3-70b-instruct-v1:0",
        "bedrock/us.meta.llama3-2-90b-instruct-v1:0",
        "groq/llama-3.1-8b-instant",
        "groq/meta-llama/llama-4-scout-17b-16e-instruct",
        # Only Bedrock's own address of these models is without tools.
        "deepseek/deepseek-r1",
        "deepseek/deepseek-reasoner",
        "together_ai/deepseek-ai/DeepSeek-R1",
        "fireworks_ai/accounts/fireworks/models/deepseek-r1",
        "deepinfra/meta-llama/Meta-Llama-3-8B-Instruct",
        "snowflake/llama4-maverick",
        "together_ai/mistralai/Mixtral-8x7B-Instruct-v0.1",
        "mistral-7b-instruct-v0.3",
        "mistral/mistral-large-latest",
        "a-model-nobody-knows",
    )

    def test_a_gateway_model_carries_what_its_name_says(self):
        for names, expected in ((self.WITHOUT, False), (self.WITH, True)):
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(supports_tools(name), expected)
                    handle = LLMDescriptor.from_litellm(
                        None, name, "custom"
                    ).to_dispatch_handle()
                    self.assertEqual(handle.supports_tools, expected)
                    entry = _litellm_entry(SimpleNamespace(pk=1), name)
                    self.assertEqual(entry["supports_tools"], expected)

    def test_the_picker_says_it_of_a_catalog_model_too(self):
        for supported in (True, False):
            entry = _llm_entry(LLM(supports_tools=supported))
            self.assertEqual(entry["supports_tools"], supported)


class SupportsVisionTests(SimpleTestCase):
    def test_current_gateway_chat_models_accept_images(self):
        for model in (
            "gpt-6.1-sol",
            "gpt-6-luna",
            "gpt-5.6-luna",
            "gemini/gemini-3.8-flash",
            "gemini/gemini-helium",
        ):
            with self.subTest(model=model):
                self.assertTrue(supports_vision(model))

    def test_audio_and_embedding_models_do_not(self):
        for model in ("gpt-4o-transcribe", "text-embedding-3-large"):
            with self.subTest(model=model):
                self.assertFalse(supports_vision(model))
