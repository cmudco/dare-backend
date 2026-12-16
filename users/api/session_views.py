"""Starting and renewing a session; dj-rest-auth's own views do the rest."""

from dj_rest_auth.jwt_auth import CookieTokenRefreshSerializer, get_refresh_view
from dj_rest_auth.views import LoginView
from django.contrib.auth import get_user_model
from django.contrib.auth.models import update_last_login
from django.core.cache import cache
from rest_framework_simplejwt.exceptions import AuthenticationFailed, TokenError
from rest_framework_simplejwt.tokens import RefreshToken

# A page that reloads mid-renewal never sees the new cookie, and presents the
# retired token again a moment later.
ROTATION_GRACE_SECONDS = 30


class SessionLoginView(LoginView):
    def login(self) -> None:
        super().login()
        # Django records this when it opens a session, which login here does not.
        update_last_login(None, self.user)


class RotatingRefreshToken(RefreshToken):
    """A refresh token that still renews for a moment after being rotated.

    Only rotation grants the grace. Logout blacklists through ``RefreshToken``,
    so a token revoked that way stops working at once.
    """

    @property
    def _grace_key(self) -> str:
        return f"rotated_refresh_token:{self['jti']}"

    def check_blacklist(self) -> None:
        try:
            super().check_blacklist()
        except TokenError:
            if not cache.get(self._grace_key):
                raise

    def blacklist(self):
        # Before the blacklisting, so a token found blacklisted above already has
        # its grace. `add`, so using it again does not extend the grace.
        cache.add(self._grace_key, True, ROTATION_GRACE_SECONDS)
        return super().blacklist()


class SessionRefreshSerializer(CookieTokenRefreshSerializer):
    token_class = RotatingRefreshToken

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except get_user_model().DoesNotExist as exc:
            raise AuthenticationFailed(
                self.error_messages["no_active_account"], "no_active_account"
            ) from exc


class SessionRefreshView(get_refresh_view()):
    serializer_class = SessionRefreshSerializer
