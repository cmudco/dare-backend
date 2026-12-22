"""
Outbound HTTP that can only reach the public internet.

DARE requests URLs that models and users choose: pages to read, MCP servers and
their OAuth endpoints, LiteLLM gateways. These transports resolve the host once,
refuse it unless every address is public, and connect only to those addresses,
in order, with the real Host header and TLS name. Every request a client sends,
redirect hops included, goes through the transport, so neither a redirect nor a
second DNS answer can reach DARE's own network.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

MAX_PORT = 65535
# A host picks how many addresses it has, and each may take a full connect timeout.
MAX_CONNECT_ATTEMPTS = 4
_UNREACHABLE = (httpx.ConnectError, httpx.ConnectTimeout)
# UnicodeError: a name DNS cannot carry, such as one with an empty label.
_UNRESOLVED = (OSError, UnicodeError)


class NonPublicAddress(httpx.ConnectError):
    """The host has no address, or one outside the public internet."""


def _checked(infos: list[tuple], port: int | None) -> list[str]:
    """The addresses to try, in order; none unless every one is public."""
    addresses = [info[4][0] for info in infos]
    # Linux resolves a port past the maximum by wrapping it around.
    if (port or 0) > MAX_PORT or not all(
        ipaddress.ip_address(address).is_global for address in addresses
    ):
        return []
    return addresses[:MAX_CONNECT_ATTEMPTS]


def public_addresses(host: str, port: int | None = None) -> list[str]:
    """The checked addresses to connect to for ``host``; empty if it is refused."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except _UNRESOLVED:
        return []
    return _checked(infos, port)


async def _public_addresses_async(host: str, port: int | None) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except _UNRESOLVED:
        return []
    return _checked(infos, port)


def is_public_url(url: str) -> bool:
    """True for an http(s) URL whose host resolves only to public addresses."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:  # not a valid host or port
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    return bool(public_addresses(parts.hostname, port))


def _pinned(request: httpx.Request, addresses: list[str]) -> list[httpx.Request]:
    """The request once per checked address, to be tried in order."""
    host = request.url.raw_host.decode("ascii")
    if not addresses:
        raise NonPublicAddress(
            f"{host} does not resolve to a public address", request=request
        )
    return [
        httpx.Request(
            request.method,
            request.url.copy_with(host=address),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host},
        )
        for address in addresses
    ]


class PublicHTTPTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        *earlier, last = _pinned(
            request,
            public_addresses(request.url.raw_host.decode("ascii"), request.url.port),
        )
        # A failed connection has sent nothing yet, so the body is still whole.
        for attempt in earlier:
            try:
                return super().handle_request(attempt)
            except _UNREACHABLE:
                continue
        return super().handle_request(last)


class AsyncPublicHTTPTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        *earlier, last = _pinned(
            request,
            await _public_addresses_async(
                request.url.raw_host.decode("ascii"), request.url.port
            ),
        )
        for attempt in earlier:
            try:
                return await super().handle_async_request(attempt)
            except _UNREACHABLE:
                continue
        return await super().handle_async_request(last)
