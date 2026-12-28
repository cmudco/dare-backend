"""Every action of the DARE MCP, read from DARE's own API.

The API's routes and their description (drf-spectacular) are the source, so an
endpoint that is added to an allowed part of DARE is offered after the next start.
The rules for what is left out are in ``mcp.domain.dare_actions``, the allowed parts
in ``mcp.domain.resources``.
"""

import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.plumbing import get_doc
from drf_spectacular.settings import spectacular_settings
from rest_framework.permissions import AND, OR, IsAdminUser

from common.permissions import IsSuperAdmin
from mcp.domain.ask_dare import NOT_OFFERED, Note
from mcp.domain.dare_actions import (
    Action,
    Endpoint,
    LeftOut,
    never_offered,
    to_action,
    why_left_out,
)
from mcp.domain.resources import resource_at

logger = logging.getLogger(__name__)

_ADMINS_ONLY = (IsAdminUser, IsSuperAdmin)
_STANDARD_BODIES = ("create", "partial_update")
_PAGING = ("page", "page_size")
# What a JSON Schema for the model keeps of an API field's description.
_FACTS = (
    "type",
    "enum",
    "description",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "minItems",
    "maxItems",
)
# One handler may answer to both at two addresses.
_CHANGING = {"POST": "changes", "PATCH": "changes"}


@dataclass(frozen=True)
class Catalog:
    actions: Mapping[str, Action]
    # The endpoints of the allowed parts that are not offered, and why.
    left_out: Tuple[Tuple[Endpoint, LeftOut], ...]
    # Notes on a method that no endpoint has any more, such as "TagViewSet.rename".
    stale_notes: Tuple[str, ...]
    # Endpoints whose own description fails; the log says how.
    unreadable: Tuple[str, ...]


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    actions: Dict[str, Action] = {}
    left_out: List[Tuple[Endpoint, LeftOut]] = []
    found, unreadable = _endpoints()
    # Noted ones first: their names count, and the search prefers them.
    for endpoint, view in sorted(found, key=lambda each: not _notes_on(*each)):
        reason = never_offered(endpoint) or _choice_of(view, endpoint)
        if reason:
            left_out.append((endpoint, reason))
            continue
        for note in _notes_on(endpoint, view) or (None,):
            reason = _add(actions, endpoint, note)
            if reason:
                left_out.append((endpoint, reason))
    answered = {(view, endpoint.handler) for endpoint, view in found}
    stale = (
        f"{view.__name__}.{handler}"
        for view in {view for _, view in found}
        for handler in getattr(view, "ask_dare", {})
        if (view, handler) not in answered
    )
    return Catalog(actions, tuple(left_out), tuple(sorted(stale)), tuple(unreadable))


def _notes_on(endpoint: Endpoint, view: type) -> Tuple[Note, ...]:
    note = getattr(view, "ask_dare", {}).get(endpoint.handler, NOT_OFFERED)
    if note is NOT_OFFERED:
        return ()
    return (note,) if isinstance(note, Note) else note


def _choice_of(view: type, endpoint: Endpoint) -> Optional[LeftOut]:
    if endpoint.handler not in getattr(view, "ask_dare", {}):
        return why_left_out(endpoint)
    return None if _notes_on(endpoint, view) else LeftOut.BY_CHOICE


def _add(
    actions: Dict[str, Action], endpoint: Endpoint, note: Optional[Note]
) -> Optional[LeftOut]:
    try:
        action = to_action(endpoint, note)
    except ValueError:
        # One wrong note must not take every other action away.
        logger.exception("Ask DARE cannot offer %s %s", endpoint.method, endpoint.path)
        return LeftOut.BROKEN
    if action.name in actions:
        return LeftOut.SAME_NAME
    actions[action.name] = action
    return None


@dataclass(frozen=True)
class _Route:
    method: str
    path: str
    handler: str
    view: Any
    operation: Optional[Mapping[str, Any]]


def _endpoints() -> Tuple[List[Tuple[Endpoint, type]], List[str]]:
    """The endpoints of the allowed parts, each with its view, and those that cannot
    be read."""
    generator = SchemaGenerator()
    routes: Dict[Tuple, _Route] = {}
    found: List[Tuple[Endpoint, type]] = []
    unreadable: List[str] = []

    @contextmanager
    def reading(method: str, path: str):
        """A serializer can fail in any way when it is described without a user. That
        costs its own endpoint, not all the others."""
        try:
            yield
        except Exception:
            logger.exception("Ask DARE cannot read %s %s", method, path)
            unreadable.append(f"{method} {path}")

    with GENERATOR_STATS.silence():
        for each in generator.endpoint_inspector_cls(None, None).get_api_endpoints():
            if resource_at(each[0]) is None:
                continue
            with reading(each[2], each[0]):
                route = _route(generator, *each)
                if route.operation is None:  # @extend_schema(exclude=True)
                    continue
                # A second address of one handler adds nothing.
                kind = _CHANGING.get(route.method, route.method)
                routes.setdefault((type(route.view), route.handler, kind), route)
        parts = generator.registry.build({}).get("schemas", {})
        records: Dict[Tuple[type, str], Mapping[str, Any]] = {}
        for route in routes.values():
            if route.method == "GET" and "{" in route.path:
                with reading(route.method, route.path):
                    fields = _properties(route.operation, parts)
                    records[(type(route.view), route.path)] = fields
        for route in routes.values():
            if f"{route.method} {route.path}" not in unreadable:
                with reading(route.method, route.path):
                    found.append((_endpoint(route, parts, records), type(route.view)))
    return found, unreadable


def _route(generator, path, regex, method, callback) -> _Route:
    view = generator.create_view(callback, method)
    path = generator.coerce_path(path, method, view)
    view.request = spectacular_settings.GET_MOCK_REQUEST(method, path, view, None)
    operation = view.schema.get_operation(path, regex, "", method, generator.registry)
    handler = getattr(view, "action", None) or method.lower()
    return _Route(method, path, handler, view, operation)


def _endpoint(route: _Route, parts, records) -> Endpoint:
    view, method, operation = route.view, route.method, route.operation
    prefix, resource = resource_at(route.path)
    # The routes call it "id" or, where a view looks things up otherwise, that.
    own_id = f"{{{resource.id_name or 'id'}}}"
    in_routes = f"{{({getattr(view, 'lookup_field', 'id')}|id)}}"
    fields, needs, declared = _fields(route, parts)
    # Its resource's own part of the address begins where the prefix ends.
    ahead, tail = _split(route.path, prefix.count("/"))
    record = f"{ahead}{tail.split('/')[0]}/" if tail.startswith("{") else ""
    record = record if (type(view), record) in records else ""
    permissions = view.get_permissions()
    return Endpoint(
        method=method,
        path=ahead + re.sub(in_routes, own_id, tail),
        tail=re.sub(in_routes, own_id, tail),
        resource=resource,
        handler=route.handler,
        paragraphs=_own_description(view, operation),
        takes={name: _facts(about, parts) for name, about in fields.items()},
        needs=frozenset(needs),
        declares_fields=declared,
        record=re.sub(in_routes, own_id, record),
        record_fields=frozenset(records.get((type(view), record), ())),
        speaks_json=_speaks_json(operation, fields),
        for_admins=any(map(_is_for_admins, permissions)),
        flag=next((p.flag for p in permissions if hasattr(p, "flag")), ""),
    )


def _fields(route: _Route, parts) -> Tuple[Mapping[str, Any], Iterable[str], bool]:
    """What it takes, what of that it needs, and whether its view says so itself."""
    operation, view = route.operation, route.view
    if route.method == "GET":
        asked = [
            p
            for p in operation.get("parameters", ())
            if p["in"] == "query" and p["name"] not in _PAGING
        ]
        needed = [p["name"] for p in asked if p.get("required")]
        return {p["name"]: {**p, **p["schema"]} for p in asked}, needed, True
    schema = _resolved(_json(operation.get("requestBody", {})), parts)
    # An extra action gets the view's serializer unless it names its own.
    is_described = "schema" in getattr(getattr(view, route.handler), "kwargs", {})
    default = AutoSchema.get_request_serializer(view.schema)
    is_default = default is not None and type(default) is type(
        view.schema.get_request_serializer()
    )
    fields = schema.get("properties", {})
    declared = (is_described and not is_default) or (
        route.handler in _STANDARD_BODIES and bool(fields)
    )
    return fields, schema.get("required", ()), declared


def _json(described: Mapping[str, Any]) -> Mapping[str, Any]:
    return described.get("content", {}).get("application/json", {}).get("schema", {})


def _speaks_json(operation: Mapping[str, Any], fields: Mapping[str, Any]) -> bool:
    spoken = [
        operation.get("requestBody", {}),
        *operation.get("responses", {}).values(),
    ]
    contents = [each["content"] for each in spoken if each.get("content")]
    uploads = any(field.get("format") == "binary" for field in fields.values())
    return not uploads and all("application/json" in each for each in contents)


def _is_for_admins(permission: Any) -> bool:
    """Also inside a combination, such as IsAuthenticated & IsAdminUser."""
    if isinstance(permission, AND):
        return _is_for_admins(permission.op1) or _is_for_admins(permission.op2)
    if isinstance(permission, OR):
        return _is_for_admins(permission.op1) and _is_for_admins(permission.op2)
    return isinstance(permission, _ADMINS_ONLY)


def _split(path: str, slashes: int) -> Tuple[str, str]:
    parts = path.split("/")
    return "/".join((*parts[:slashes], "")), "/".join(parts[slashes:])


def _own_description(view, operation: Mapping[str, Any]) -> Tuple[str, ...]:
    """What is said about this very endpoint, not what the view says of all."""
    said = operation.get("description", "")
    said = "" if said == get_doc(type(view)) else said
    paragraphs = (*operation.get("summary", "").split("\n\n"), *said.split("\n\n"))
    return tuple(" ".join(each.split()) for each in paragraphs if each.strip())


def _properties(operation: Mapping[str, Any], parts) -> Mapping[str, Any]:
    answer = _json(operation.get("responses", {}).get("200", {}))
    return _resolved(answer, parts).get("properties", {})


def _resolved(schema: Mapping[str, Any], parts) -> Dict[str, Any]:
    """The schema with what it refers to written out."""
    schema = dict(schema)
    while refers := schema.pop("$ref", None) or schema.pop("allOf", None):
        target = (
            parts[refers.rsplit("/", 1)[1]] if isinstance(refers, str) else refers[0]
        )
        schema = {**target, **schema}
    return schema


def _facts(schema: Mapping[str, Any], parts) -> Dict[str, Any]:
    schema = _resolved(schema, parts)
    facts = {name: schema[name] for name in _FACTS if name in schema}
    if "items" in schema:
        facts["items"] = _facts(schema["items"], parts)
    return facts
