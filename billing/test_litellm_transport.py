from unittest.mock import patch

import httpx
import openai
from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from billing.litellm_probe import probe_litellm_connection
from conversations.models import LLM
from core.services.custom_llm_service import CustomLLMService
from core.services.openai_service import OpenAIService

HOSTS = {
    "gateway.pittsburgh.example": "93.184.215.14",
    "litellm.internal.example": "10.0.0.5",
}
PUBLIC = "https://gateway.pittsburgh.example/v1"
PRIVATE = "http://litellm.internal.example:4000/v1"
MODELS = {"object": "list", "data": [{"id": "gpt-6", "object": "model"}]}


class GatewayTransportTests(SimpleTestCase):
    """A key's gateway is public, or one the operator listed."""

    def setUp(self):
        self.reply = {"status_code": 200, "json": MODELS}
        self.connected = []

        def handle(request):
            self.connected.append(request.url.host)
            return httpx.Response(**self.reply)

        def getaddrinfo(host, port, *args, **kwargs):
            return [(2, 1, 6, "", (HOSTS[host], port))]

        for patcher in (
            patch(
                "core.helpers.public_http.socket.getaddrinfo", side_effect=getaddrinfo
            ),
            patch.object(httpx.HTTPTransport, "handle_request", side_effect=handle),
            patch.object(
                httpx.AsyncHTTPTransport, "handle_async_request", side_effect=handle
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _list(self, *gateways):
        return patch("config.env.LITELLM_PRIVATE_GATEWAYS", list(gateways))

    def test_the_connection_test_reaches_public_and_listed_gateways_only(self):
        for url, listed, connected in (
            (PUBLIC, [], ["93.184.215.14"]),
            (PRIVATE, [], []),
            (PRIVATE, ["litellm.internal.example:5000"], []),
            (
                PRIVATE,
                ["litellm.internal.example:4000"],
                ["litellm.internal.example"],
            ),
        ):
            with self.subTest(url=url, listed=listed), self._list(*listed):
                self.connected.clear()
                result = probe_litellm_connection(url, "key")
                self.assertEqual(self.connected, connected)
                self.assertEqual(result.ok, bool(connected))

    def test_chat_and_document_calls_reach_public_and_listed_gateways_only(self):
        @async_to_sync
        async def list_models(service_class, url):
            llm = LLM(identifier="gpt-6", name="GPT-6", provider="custom")
            service = service_class(llm=llm, api_key="key", base_url=url)
            try:
                await service.client.with_options(max_retries=0).models.list()
            finally:
                await service.close()

        for service_class in (CustomLLMService, OpenAIService):
            with self.subTest(service=service_class.__name__):
                self.connected.clear()
                with self._list(), self.assertRaises(openai.APIConnectionError):
                    list_models(service_class, PRIVATE)
                self.assertEqual(self.connected, [])

                list_models(service_class, PUBLIC)
                with self._list("litellm.internal.example:4000"):
                    list_models(service_class, PRIVATE)
                self.assertEqual(
                    self.connected, ["93.184.215.14", "litellm.internal.example"]
                )

    def test_a_failed_connection_test_does_not_repeat_the_reply(self):
        for reply in (
            {"status_code": 401, "text": "reply body"},
            {"status_code": 500, "text": "reply body"},
            {"status_code": 200, "text": "reply body"},
            {"status_code": 200, "json": {"detail": "reply body"}},
        ):
            with self.subTest(reply=reply):
                self.reply = reply
                result = probe_litellm_connection(PUBLIC, "key")
                self.assertFalse(result.ok)
                self.assertTrue(result.error)
                self.assertNotIn("reply body", result.error)
