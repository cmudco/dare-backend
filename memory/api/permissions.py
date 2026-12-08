"""Permissions specific to the memory API."""

from django.utils.translation import gettext_lazy as _
from rest_framework.permissions import BasePermission

from memory.services import group_memory


class IsGroupMemoryEnabled(BasePermission):
    message = _("Group memory is not enabled for your account.")

    def has_permission(self, request, view):
        return group_memory.is_enabled(request.user)
