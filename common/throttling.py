import hashlib
import math

from django.utils.translation import gettext as _
from rest_framework.exceptions import Throttled
from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


class EmailRateThrottle(SimpleRateThrottle):
    """Limits tries at one account from one address, per endpoint.

    Counting by address alone would block a classroom, or everyone signing in
    through Socratic Bots, for one person's mistakes.
    """

    scope = "email"

    def get_cache_key(self, request, view):
        data = request.data if isinstance(request.data, dict) else {}
        email = str(data.get("email") or "").strip().casefold()
        if not email:
            return None
        target = f"{type(view).__name__}:{self.get_ident(request)}:{email}"
        ident = hashlib.sha256(target.encode()).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": ident}

    def throttle_failure(self):
        minutes = math.ceil(self.wait() / 60)
        raise Throttled(
            detail=_("Too many tries for this account. Try again in %(minutes)d min.")
            % {"minutes": minutes}
        )


SIGN_IN_THROTTLES = [UserRateThrottle, EmailRateThrottle]
