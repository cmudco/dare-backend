"""Key casing for payloads that do not go through the REST renderer."""

from typing import Any

from djangorestframework_camel_case.settings import api_settings
from djangorestframework_camel_case.util import camelize


def camelize_payload(data: Any) -> Any:
    """``data`` with camelCase keys, by the same rules as a REST response."""
    return camelize(data, **api_settings.JSON_UNDERSCOREIZE)
