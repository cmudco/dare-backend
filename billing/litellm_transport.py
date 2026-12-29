"""
HTTP transports for LiteLLM gateways, whose address the key's owner types in.

They reach the public internet, plus the private gateways the operator lists in
``LITELLM_PRIVATE_GATEWAYS``. The list is checked on every request, so a listed
gateway cannot redirect DARE to an address that is not on it.
"""

import httpx

from config import env
from core.helpers.public_http import AsyncPublicHTTPTransport, PublicHTTPTransport


def _is_listed(url: httpx.URL) -> bool:
    return url.netloc.decode("ascii") in env.LITELLM_PRIVATE_GATEWAYS


class GatewayTransport(PublicHTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if _is_listed(request.url):
            return super(PublicHTTPTransport, self).handle_request(request)
        return super().handle_request(request)


class AsyncGatewayTransport(AsyncPublicHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if _is_listed(request.url):
            return await super(AsyncPublicHTTPTransport, self).handle_async_request(
                request
            )
        return await super().handle_async_request(request)
