"""Which HTTP routes a student can reach while an assessment is running.

The list names what is open, so a route added later is closed until someone
decides otherwise.
"""

import re
from typing import AbstractSet, Mapping, Tuple

from assessments.constants import AssessmentFeature

# Conversation ids are upper-case, so they never collide with a named action
# such as ``bulk-delete``.
_CONVERSATION = r"[A-Z0-9]+"

_OPEN_ROUTES: Tuple[re.Pattern, ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"^/users/api/(dj-rest-auth|sso|token-health|verify-otp|setup-2fa)/",
        r"^/api/assessments/",
        r"^/api/conversations/$",
        r"^/api/conversations/update-sort-order/$",
        rf"^/api/conversations/{_CONVERSATION}/$",
        rf"^/api/conversations/{_CONVERSATION}/(messages|favorite)/$",
        r"^/api/messages/\d+/(soft-delete/)?$",
        r"^/api/llms/(all_models/)?$",
        r"^/api/model-cards/",
        r"^/api/feature-flags/me/$",
        r"^/api/notifications/",
        r"^/api/release-notes/",
        r"^/api/feedback/$",
        r"^/api/billing/wallets/(active/)?$",
    )
)

_FEATURE_ROUTES: Mapping[AssessmentFeature, Tuple[re.Pattern, ...]] = {
    AssessmentFeature.ARTIFACTS: (
        re.compile(r"^/api/artifacts/"),
        re.compile(rf"^/api/conversations/{_CONVERSATION}/artifacts/"),
        re.compile(r"^/api/skills/"),
    ),
}


def is_route_open(path: str, allowed_features: AbstractSet[str]) -> bool:
    """Whether ``path`` is reachable under an assessment allowing ``allowed_features``."""
    if any(pattern.match(path) for pattern in _OPEN_ROUTES):
        return True
    return any(
        pattern.match(path)
        for feature, patterns in _FEATURE_ROUTES.items()
        if feature in allowed_features
        for pattern in patterns
    )
