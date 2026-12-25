"""Serialize and rebuild the typed payload behind a workflow node.

A node reaches its data through a GenericForeignKey, so the content type
travels as its natural key — ``ContentType`` primary keys are per-installation
and mean nothing in the account that receives the archive.

Scalar columns are read generically rather than listed per type: there are six
node-data models and a listing would rot the first time one gains a field.
Relationships are the opposite — each one is a decision about what survives a
move between accounts, so they are named explicitly here.
"""

from typing import Any, Dict, List, Optional

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist

from conversations.models import LLM
from workflows.models.nodes import BaseNodeData

# Named relations are resolved by hand below; everything else is dropped.
# Files, tags, agents and MCP servers do not survive a move between accounts:
# the rows they point at belong to the old account or to a catalog the new
# deployment may not have.
_PROMPT_RELATION = "prompt"
_LLM_RELATION = "llm"


def node_data_payload(data_object) -> Optional[Dict[str, Any]]:
    """Serialize a node-data row, or ``None`` when the node has no payload."""
    if data_object is None:
        return None

    model = type(data_object)
    payload = {
        "model": model._meta.label_lower,
        "fields": {name: getattr(data_object, name) for name in _scalar_fields(model)},
    }
    if _has_field(model, _PROMPT_RELATION):
        payload["prompt_ref"] = getattr(data_object, "prompt_id")
    if _has_field(model, _LLM_RELATION):
        payload["model_identifier"] = (
            data_object.llm.identifier if data_object.llm_id else None
        )
    return payload


def create_node_data(payload: Optional[Dict[str, Any]], prompt_map: Dict[Any, Any]):
    """Rebuild a node-data row from its payload.

    Returns ``(instance, content_type)``; ``(None, None)`` when the payload is
    missing or names anything but a node-data model.
    """
    if not isinstance(payload, dict):
        return None, None

    model = _resolve_model(payload.get("model"))
    if model is None:
        return None, None

    fields = payload.get("fields") or {}
    values = {name: fields[name] for name in _scalar_fields(model) if name in fields}

    if _has_field(model, _PROMPT_RELATION):
        values["prompt"] = prompt_map.get(payload.get("prompt_ref"))
    if _has_field(model, _LLM_RELATION):
        values["llm"] = _resolve_llm(payload.get("model_identifier"))

    instance = model.objects.create(**values)
    return instance, ContentType.objects.get_for_model(model)


def _scalar_fields(model) -> List[str]:
    """The columns an archive carries, for writing one and for reading one back."""
    return [
        field.name
        for field in model._meta.concrete_fields
        if not field.is_relation and not field.primary_key and not _is_auto(field)
    ]


def _is_auto(field) -> bool:
    return getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False)


def _has_field(model, name: str) -> bool:
    try:
        model._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return True


def _resolve_model(label: Any):
    """The node-data model an archive names. The label is the uploader's text."""
    return next(
        (m for m in BaseNodeData.__subclasses__() if m._meta.label_lower == label),
        None,
    )


def _resolve_llm(identifier: Optional[str]):
    if not identifier:
        return None
    return LLM.objects.filter(identifier=identifier).first()
