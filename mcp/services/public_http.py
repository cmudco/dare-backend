"""
Outbound HTTP that can only reach the public internet.

DARE requests URLs that models and users choose: pages to read, MCP servers and
their OAuth endpoints. These transports resolve the host once, refuse it unless
every address is public, and connect to that exact address with the real Host
header and TLS name. Every request a client sends, redirect hops included, goes
through the transport, so neither a redirect nor a second DNS answer can reach
DARE's own network.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx


class NonPublicAddress(httpx.ConnectError):
    """The host resolves to an address outside the public internet."""


def _first_public(addresses: list[str]) -> str | None:
    """The address to connect to, or None unless every address is public."""
    if not addresses or not all(
        ipaddress.ip_address(address).is_global for address in addresses
    ):
        return None
    return addresses[0]


def public_address(host: str, port: int | None = None) -> str | None:
    """The checked address to connect to for ``host``, or None."""
    try:
        infos = socket.getaddrinfo(host, port)
    except OSError:
        return None
    return _first_public([info[4][0] for info in infos])


async def _public_address_async(host: str, port: int | None) -> str | None:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port)
    except OSError:
        return None
    return _first_public([info[4][0] for info in infos])


def is_public_url(url: str) -> bool:
    """True for an http(s) URL whose host resolves only to public addresses."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    return public_address(parts.hostname, parts.port) is not None


def _pinned(request: httpx.Request, address: str | None) -> httpx.Request:
    host = request.url.raw_host.decode("ascii")
    if address is None:
        raise NonPublicAddress(f"{host} is not a public address", request=request)
    return httpx.Request(
        request.method,
        request.url.copy_with(host=address),
        headers=request.headers,
        stream=request.stream,
        extensions={**request.extensions, "sni_hostname": host},
    )


class PublicHTTPTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        address = public_address(request.url.raw_host.decode("ascii"), request.url.port)
        return super().handle_request(_pinned(request, address))


class AsyncPublicHTTPTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        address = await _public_address_async(
            request.url.raw_host.decode("ascii"), request.url.port
        )
        return await super().handle_async_request(_pinned(request, address))
