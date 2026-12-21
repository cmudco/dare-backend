from unittest.mock import patch

import httpx
from django.test import SimpleTestCase

from core.helpers.public_http import public_addresses
from mcp.services.web_fetch import _direct_pdf_text, _probe_reason

PUBLIC_ADDRESS = "93.184.215.14"


def _resolves_to(address):
    return patch(
        "core.helpers.public_http.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", (address, 443))],
    )


def _resolves_by_host(hosts):
    def getaddrinfo(host, port, **kwargs):
        return [(2, 1, 6, "", (hosts.get(host, host), 443))]

    return patch("core.helpers.public_http.socket.getaddrinfo", side_effect=getaddrinfo)


def _resolves_public_then(address):
    """A name that looks public on the first lookup and points inside on any
    later one: the check and the connection must not each look it up."""
    answers = iter([PUBLIC_ADDRESS])

    def getaddrinfo(host, port, **kwargs):
        return [(2, 1, 6, "", (next(answers, address), 443))]

    return patch("core.helpers.public_http.socket.getaddrinfo", side_effect=getaddrinfo)


def _serving(routes):
    """Answer requests at the transport, so every request that would leave DARE,
    redirect hops included, is recorded in ``sent`` by the URL it was for, and in
    ``connected`` by the address, Host header and TLS name it went out with."""
    sent, connected = [], []

    def handle_request(request):
        url = f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode()}"
        sent.append(url)
        connected.append(
            (
                request.url.host,
                request.headers["host"],
                request.extensions.get("sni_hostname"),
            )
        )
        status, location = routes[url]
        return httpx.Response(
            status, headers={"location": location} if location else {}
        )

    patcher = patch.object(
        httpx.HTTPTransport, "handle_request", side_effect=handle_request
    )
    return sent, connected, patcher


class ProbeGuardTests(SimpleTestCase):
    def test_a_redirect_into_the_internal_network_is_never_followed(self):
        hosts = {"example.org": PUBLIC_ADDRESS, "db.internal": "10.0.0.5"}
        for target in (
            "http://127.0.0.1:8000/admin/",
            "http://169.254.169.254/latest/meta-data/",
            "https://db.internal/",
        ):
            sent, _, transport = _serving(
                {"https://example.org/page": (302, target), target: (404, None)}
            )
            with self.subTest(target=target), _resolves_by_host(hosts), transport:
                self.assertIsNone(_probe_reason("https://example.org/page"))
                self.assertEqual(sent, ["https://example.org/page"])

    def test_a_public_redirect_is_followed_to_its_status(self):
        hosts = {"example.org": PUBLIC_ADDRESS, "www.example.org": PUBLIC_ADDRESS}
        _, _, transport = _serving(
            {
                "https://example.org/page": (301, "https://www.example.org/page"),
                "https://www.example.org/page": (404, None),
            }
        )
        with _resolves_by_host(hosts), transport:
            reason = _probe_reason("https://example.org/page")
        self.assertIn("HTTP 404", reason)

    def test_the_connection_goes_to_the_address_that_was_checked(self):
        sent, connected, transport = _serving({"https://example.org/page": (404, None)})
        with _resolves_public_then("127.0.0.1"), transport:
            _probe_reason("https://example.org/page")
        self.assertEqual(sent, ["https://example.org/page"])
        self.assertEqual(connected, [(PUBLIC_ADDRESS, "example.org", "example.org")])


class DirectPdfGuardTests(SimpleTestCase):
    def test_internal_addresses_are_never_fetched(self):
        for address in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"):
            with self.subTest(address=address), _resolves_to(address):
                self.assertEqual(public_addresses("example.org"), [])

    def test_a_public_address_is_allowed(self):
        with _resolves_to(PUBLIC_ADDRESS):
            self.assertEqual(public_addresses("example.org"), [PUBLIC_ADDRESS])

    def test_a_host_resolving_inside_is_not_downloaded(self):
        sent, _, transport = _serving({})
        with _resolves_to("127.0.0.1"), transport:
            self.assertEqual(_direct_pdf_text("https://example.org/a.pdf"), "")
        self.assertEqual(sent, [])
