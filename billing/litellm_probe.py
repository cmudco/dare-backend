"""
Connection probe for LiteLLM proxy keys.

LiteLLM serves an OpenAI-compatible HTTP API at `<base>/v1/...`; the lightest
reachability + auth check is hitting `GET /v1/models`. Only the model id is
kept: a gateway's `litellm_provider` names the upstream vendor, which says
nothing about how DARE reaches the model, and reading it as a transport was
a source of misrouting.
"""

import logging
from dataclasses import dataclass, field
from typing import List

import httpx
from django.utils.translation import gettext as _

from billing.litellm_transport import GatewayTransport
from core.helpers.public_http import NonPublicAddress

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProbedModel:
    name: str


@dataclass
class LiteLLMProbeResult:
    ok: bool
    models: List[ProbedModel] = field(default_factory=list)
    error: str = ""

    @property
    def model_names(self) -> List[str]:
        return [m.name for m in self.models]


def probe_litellm_connection(
    base_url: str, api_key: str, *, timeout: float = 10.0
) -> LiteLLMProbeResult:
    # OpenAI-SDK convention: `base_url` is the API root (typically ending in
    # `/v1`), and endpoint paths are appended directly. We mirror that here
    # so the probe URL matches what the dispatcher will hit. If the caller
    # didn't include `/v1`, we add it once — never double-append.
    root = base_url.rstrip("/")
    if not root.rstrip("/").endswith("/v1"):
        root = root + "/v1"
    url = root + "/models"
    # Bytes, so a key pasted with a non-ASCII character is refused by the gateway.
    headers = {"Authorization": f"Bearer {api_key}".encode()}
    try:
        with httpx.Client(transport=GatewayTransport(), timeout=timeout) as client:
            response = client.get(url, headers=headers)
    except NonPublicAddress:
        return _failed(
            _(
                "This address is not on the public internet. If it is your "
                "organization's own gateway, ask your DARE administrator to allow it."
            )
        )
    except httpx.HTTPError as error:
        logger.info("LiteLLM gateway did not answer: %r", error)
        return _failed(
            _(
                "DARE could not connect to the gateway. Check the base URL, and that "
                "an https address has a valid certificate."
            )
        )

    if response.status_code in (401, 403):
        return _failed(
            _("The gateway refused this API key (HTTP %(status)s).")
            % {"status": response.status_code}
        )
    if response.status_code != 200:
        return _failed(
            _("The gateway answered with HTTP %(status)s. Check the base URL.")
            % {"status": response.status_code}
        )
    try:
        entries = response.json()["data"]
    except (ValueError, KeyError, TypeError):
        entries = None
    if not isinstance(entries, list):
        return _failed(
            _("This address did not answer like a LiteLLM gateway. Check the base URL.")
        )
    return LiteLLMProbeResult(
        ok=True,
        models=[
            ProbedModel(name=str(entry["id"]))
            for entry in entries
            if isinstance(entry, dict) and entry.get("id")
        ],
    )


def _failed(error: str) -> LiteLLMProbeResult:
    return LiteLLMProbeResult(ok=False, error=error)
