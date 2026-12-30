"""Calls DARE's own HTTP API as a user, inside the process.

The request carries a real access token for the user, so the view's
authentication, permissions, feature checks and validation all apply, exactly
as when the user does it in the app.
"""

import json
from io import BytesIO
from typing import Any, Dict, Optional
from urllib.parse import urlencode, urlsplit

from django.core.handlers.wsgi import WSGIRequest
from django.db import transaction
from django.urls import resolve
from rest_framework.response import Response
from rest_framework.utils.encoders import JSONEncoder
from rest_framework_simplejwt.tokens import AccessToken

from config import env


class ApiRefused(Exception):
    """The API turned the call down; the message says why, for the user."""


def call_api(
    user,
    method: str,
    path: str,
    *,
    query: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
) -> Any:
    """The answer's data as plain JSON values. Raises ApiRefused, leaving
    nothing half done."""
    request = _request(user, method, path, query or {}, body or {})
    match = resolve(path)
    request.resolver_match = match
    with transaction.atomic():
        response = match.func(request, *match.args, **match.kwargs)
        if not isinstance(response, Response):
            raise ApiRefused("This is a file. The user can open it on its page.")
        if response.status_code >= 400:
            raise ApiRefused(_reason(response))
    return json.loads(json.dumps(response.data, cls=JSONEncoder))


def _request(user, method, path, query, body) -> WSGIRequest:
    payload = json.dumps(body).encode()
    here = urlsplit(env.DARE_BACKEND_URL or "http://localhost")
    return WSGIRequest(
        {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": urlencode(query, doseq=True),
            "SERVER_PROTOCOL": "HTTP/1.1",
            "SERVER_NAME": here.hostname,
            "SERVER_PORT": str(here.port or (443 if here.scheme == "https" else 80)),
            "HTTP_HOST": here.netloc,
            "HTTP_ORIGIN": env.DARE_FRONTEND_URL or "",
            "HTTP_AUTHORIZATION": f"Bearer {AccessToken.for_user(user)}",
            "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(payload)),
            "wsgi.url_scheme": here.scheme,
            "wsgi.input": BytesIO(payload),
        }
    )


def _reason(response) -> str:
    if response.status_code >= 500:
        return "DARE could not do this right now."
    if response.status_code == 404:
        return "It was not found. It may have been deleted."
    return " ".join(_sentences(response.data)) or "DARE did not allow this."


def _sentences(problem: Any, field: str = "") -> list:
    """An API error, whatever its shape, as short sentences."""
    if isinstance(problem, dict):
        return [
            sentence
            for name, value in problem.items()
            if name not in ("code", "error_code")
            for sentence in _sentences(
                value,
                (
                    ""
                    if name in ("detail", "error", "message", "non_field_errors")
                    else name
                ),
            )
        ]
    if isinstance(problem, (list, tuple)):
        return [sentence for item in problem for sentence in _sentences(item, field)]
    return [f"{field}: {problem}" if field else str(problem)]
