"""Sentry setup and configuration"""

import sentry_sdk
from django.core.exceptions import DisallowedHost
from sentry_sdk.consts import SPANDATA
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import ignore_logger
from sentry_sdk.integrations.rq import RqIntegration
from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber


class QueryStringScrubber(EventScrubber):
    """Drops URL query strings, which carry search text and sign-in codes."""

    def __init__(self):
        super().__init__(denylist=[*DEFAULT_DENYLIST, SPANDATA.HTTP_QUERY])

    def scrub_request(self, event):
        super().scrub_request(event)
        event.get("request", {}).pop("query_string", None)


def init_sentry(*, dsn, environment="development", traces_sample_rate=0.1):
    """
    Initializes sentry

    Args:
        dsn (str): the sentry DSN key
        environment (str): deployment this process belongs to (development,
            staging, production). Without it every server reports as
            "production" and the environment filter is useless.
        traces_sample_rate (float): fraction of requests traced for performance.
    """
    # httpx logs every outgoing URL with its query string. Sentry's own httpx
    # integration already records the call without it.
    ignore_logger("httpx")
    sentry_sdk.init(
        dsn=dsn,
        integrations=[
            DjangoIntegration(),
            RqIntegration(),
        ],
        environment=environment,
        traces_sample_rate=traces_sample_rate,
        # Local variables and request bodies can hold prompts and replies.
        include_local_variables=False,
        max_request_body_size="never",
        # Raised when a scanner requests the server by raw IP instead of a
        # configured hostname. Django is rejecting the request correctly, so
        # the event carries no signal.
        ignore_errors=[DisallowedHost],
        event_scrubber=QueryStringScrubber(),
    )
