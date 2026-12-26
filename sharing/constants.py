from django.db import models

APP_NAME = "sharing"

# Mapping of shareable entity type labels to (app_label, model_name) tuples.
# Used to resolve ContentType objects from user-provided type strings.
SHAREABLE_MODELS = {
    "conversation": ("conversations", "conversation"),
    "workflow": ("workflows", "workflow"),
    "prompt": ("prompts", "prompt"),
    "project": ("projects", "personalproject"),
}

# Where the recipient finds what was shared with them.
SHARED_ITEMS_PATHS = {
    "conversation": "/conversation?tab=shared",
    "workflow": "/workflows?tab=shared",
    "prompt": "/templates/prompts?tab=shared",
    "project": "/projects?tab=shared",
}


class SharingErrorCode:
    """Error codes for sharing API responses."""
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    INVALID_ENTITY_TYPE = "invalid_entity_type"
    FORWARDED_SHARE_NOT_ALLOWED = "forwarded_share_not_allowed"
    SELF_SHARE = "self_share"
    USER_NOT_FOUND = "user_not_found"
    ALREADY_SHARED = "already_shared"


class SharingErrorMessage:
    """Error messages for sharing API responses."""
    PERMISSION_DENIED = "You do not have permission to share this item."
    NOT_FOUND = "Item not found."
    INVALID_ENTITY_TYPE = "Invalid entity type. Must be one of: conversation, workflow, prompt, project."
    FORWARDED_SHARE_NOT_ALLOWED = "Forwarded copies cannot be shared again."
    SELF_SHARE = "You cannot share an item with yourself."
    USER_NOT_FOUND = "User not found."
    ALREADY_SHARED = "This item is already shared with this user."
