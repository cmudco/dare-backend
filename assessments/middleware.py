from django.http import JsonResponse
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from assessments.constants import ASSESSMENT_LOCKED_CODE, ASSESSMENT_LOCKED_MESSAGE
from assessments.domain.routes import is_route_open
from assessments.services.participation import running_assessment_for

_NO_FEATURES: frozenset = frozenset()


class AssessmentLockMiddleware:
    """Refuse the routes a running assessment closes to its student.

    Only requests carrying a valid access token are judged: anything else is
    left for the view to authenticate or reject as it does today.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.authenticator = JWTAuthentication()

    def __call__(self, request):
        if not is_route_open(request.path, _NO_FEATURES) and self._is_locked(request):
            return JsonResponse(
                {
                    "detail": str(ASSESSMENT_LOCKED_MESSAGE),
                    "code": ASSESSMENT_LOCKED_CODE,
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        return self.get_response(request)

    def _is_locked(self, request) -> bool:
        try:
            authenticated = self.authenticator.authenticate(request)
        except AuthenticationFailed:
            return False
        if authenticated is None:
            return False
        running = running_assessment_for(authenticated[0])
        return running is not None and not is_route_open(
            request.path, frozenset(running.allowed_features)
        )
