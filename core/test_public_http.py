from unittest.mock import patch

import httpx
from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from core.helpers.public_http import (
    AsyncPublicHTTPTransport,
    NonPublicAddress,
    PublicHTTPTransport,
    is_public_url,
)

FIRST, SECOND, PRIVATE = "93.184.215.14", "93.184.215.15", "10.0.0.5"


def _resolves_to(*addresses):
    return patch(
        "core.helpers.public_http.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", (address, 443)) for address in addresses],
    )


class CheckedAddressTests(SimpleTestCase):
    def _sync_get(self):
        with httpx.Client(transport=PublicHTTPTransport()) as client:
            return client.get("https://www.nps.example/parks")

    @async_to_sync
    async def _async_get(self):
        async with httpx.AsyncClient(transport=AsyncPublicHTTPTransport()) as client:
            return await client.get("https://www.nps.example/parks")

    def _tried(self, get, *addresses):
        """The addresses a request connected to when only SECOND answers."""
        tried = []

        def handle(request):
            tried.append(request.url.host)
            if request.url.host != SECOND:
                raise httpx.ConnectError("no answer", request=request)
            return httpx.Response(200)

        with (
            _resolves_to(*addresses),
            patch.object(httpx.HTTPTransport, "handle_request", side_effect=handle),
            patch.object(
                httpx.AsyncHTTPTransport, "handle_async_request", side_effect=handle
            ),
        ):
            try:
                self.assertEqual(get().status_code, 200)
            except NonPublicAddress:
                self.assertEqual(tried, [])
        return tried

    def test_the_next_checked_address_is_tried_when_one_does_not_answer(self):
        for get in (self._sync_get, self._async_get):
            with self.subTest(get=get.__name__):
                self.assertEqual(self._tried(get, FIRST, SECOND), [FIRST, SECOND])

    def test_a_host_with_any_private_address_is_not_contacted(self):
        for get in (self._sync_get, self._async_get):
            with self.subTest(get=get.__name__):
                self.assertEqual(self._tried(get, SECOND, PRIVATE), [])

    def test_a_url_with_an_invalid_port_is_not_public(self):
        with _resolves_to(FIRST):
            self.assertTrue(is_public_url("https://www.nps.example:8443/mcp"))
            self.assertFalse(is_public_url("https://www.nps.example:99999/mcp"))
