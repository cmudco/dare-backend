from dj_rest_auth.views import (
    LogoutView,
    PasswordChangeView,
    PasswordResetConfirmView,
    PasswordResetView,
    UserDetailsView,
)
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from users.api.views import (
    AccountDeletionView,
    CustomResendEmailVerificationView,
    CustomVerifyEmailView,
    UserStatsView,
    VectorDBViewSet,
    ChunkingSettingsViewSet,
    AccessCodeCheckView,
    AvatarViewSet,
    InternalSetRoleView,
    InternalAccessCodeSyncView,
    InternalVoiceAccessCodeView,
    token_health_check,
)
from users.api.oidc_views import (
    SsoConfigView,
    SsoTokenView,
    sso_complete,
    sso_login,
)
from common.throttling import SIGN_IN_THROTTLES
from users.constants import APP_NAME
from users.api.access_requests import AccessRequestView, SignupOptionsView
from users.api.registration import CustomRegisterView
from users.api.session_views import SessionLoginView, SessionRefreshView

app_name = APP_NAME

router = DefaultRouter()
router.register(r'vector-db', VectorDBViewSet, basename='vector-db')
router.register(r'chunking', ChunkingSettingsViewSet, basename='chunking')
router.register(r'avatar', AvatarViewSet, basename='avatar')

urlpatterns = [
    path(
        "dj-rest-auth/registration/", CustomRegisterView.as_view(), name="rest_register"
    ),
    path("access-requests/", AccessRequestView.as_view(), name="access-request"),
    path("signup-options/", SignupOptionsView.as_view(), name="signup-options"),
    # Each dj-rest-auth view is listed by hand. Including its urls would serve the
    # same views a second time, without the limits set here.
    path("dj-rest-auth/registration/verify-email/", CustomVerifyEmailView.as_view(), name="rest_verify_email"),
    path(
        "dj-rest-auth/registration/resend-email/",
        CustomResendEmailVerificationView.as_view(throttle_classes=SIGN_IN_THROTTLES),
        name="rest_resend_email",
    ),
    path("dj-rest-auth/login/", SessionLoginView.as_view(), name="rest_login"),
    path(
        "dj-rest-auth/password/reset/",
        PasswordResetView.as_view(throttle_classes=SIGN_IN_THROTTLES),
        name="rest_password_reset",
    ),
    path(
        "dj-rest-auth/token/refresh/",
        SessionRefreshView.as_view(),
        name="token_refresh",
    ),
    path(
        "dj-rest-auth/password/reset/confirm/",
        PasswordResetConfirmView.as_view(),
        name="rest_password_reset_confirm",
    ),
    path(
        "dj-rest-auth/password/change/",
        PasswordChangeView.as_view(),
        name="rest_password_change",
    ),
    path("dj-rest-auth/logout/", LogoutView.as_view(), name="rest_logout"),
    path("dj-rest-auth/user/", UserDetailsView.as_view(), name="rest_user_details"),

    path("sso/config/", SsoConfigView.as_view(), name="sso-config"),
    path("sso/login/", sso_login, name="sso-login"),
    path("sso/complete/", sso_complete, name="sso-complete"),
    path("sso/token/", SsoTokenView.as_view(), name="sso-token"),

    path("account/", AccountDeletionView.as_view(), name="account-delete"),
    path("stats/", UserStatsView.as_view(), name="user-stats"),
    path("token-health/", token_health_check, name="token-health-check"),
    path("access-codes/check/", AccessCodeCheckView.as_view(), name="access-code-check"),
    path("internal/set-role/", InternalSetRoleView.as_view(), name="internal-set-role"),
    path("internal/sync-access-code/", InternalAccessCodeSyncView.as_view(), name="internal-sync-access-code"),
    path("internal/voice-access-codes/", InternalVoiceAccessCodeView.as_view(), name="internal-voice-access-codes"),

    path("", include(router.urls)),
]


