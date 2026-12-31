"""Rewriting every encrypted value in the database, for a new key or format."""

from typing import Callable, List

from cryptography.exceptions import InvalidTag
from django.db import transaction
from django.db.models import TextField, Value
from django.db.models.functions import Cast

from core.fields import EncryptedCharField


def rewrite_encrypted_values(apps, convert: Callable[[str], str]) -> List[str]:
    """Replace each stored value with ``convert(stored)``, encrypted text to encrypted text.

    Returns where the values are that no key could open; those stay as they were.
    ``apps`` is Django's app registry, or the one a migration gets.
    """
    unreadable = []

    def converted(stored: str, place: str) -> str:
        try:
            return convert(stored) if stored else stored
        except (InvalidTag, ValueError):
            unreadable.append(place)
            return stored

    with transaction.atomic():
        for model in apps.get_models():
            for field in model._meta.local_concrete_fields:
                if not isinstance(field, EncryptedCharField):
                    continue
                name = field.name
                # As plain text, past the encryption the field itself applies.
                rows = model._base_manager.annotate(stored=Cast(name, TextField()))
                for pk, stored in rows.exclude(stored=None).values_list("pk", "stored"):
                    text = converted(stored, f"{model._meta.label}.{name} id={pk}")
                    model._base_manager.filter(pk=pk).update(
                        **{name: Value(text, output_field=TextField())}
                    )

        connections = apps.get_model("mcp", "UserMCPConnection")._base_manager
        for pk, saved in connections.values_list("pk", "encrypted_credentials"):
            place = f"mcp.UserMCPConnection.encrypted_credentials id={pk}"
            connections.filter(pk=pk).update(
                encrypted_credentials={
                    key: converted(stored, place) for key, stored in saved.items()
                }
            )
    return unreadable
