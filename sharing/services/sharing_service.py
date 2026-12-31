"""
Sharing Service

Handles sharing items (conversations, workflows, prompts) with specific users
by email or with all users in the same access code group.
Centralizes all sharing business logic.
"""
import logging
from typing import Iterable, List, Optional

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet

from conversations.services.source_groups import share_group_files
from notifications.constants import NotificationCategory
from notifications.services import announce, notify_all
from sharing.constants import (
    SHARED_ITEMS_PATHS,
    SHAREABLE_MODELS,
    SharingErrorCode,
    SharingErrorMessage,
)
from sharing.models import SharedItem
from sharing.services.dtos import ShareFailure, ShareResult, ShareSuccess
from users.models import User

logger = logging.getLogger(__name__)


class SharingValidationError(Exception):
    """Raised when a sharing operation fails validation."""

    def __init__(self, message: str, error_code: str):
        super().__init__(message)
        self.error_code = error_code


class SharingService:
    """Service for user-specific sharing operations."""

    @staticmethod
    def _get_model_manager(model_class):
        """Return the preferred manager for shareable models."""
        manager = getattr(model_class, "active_objects", None)
        if manager is not None:
            return manager

        manager = getattr(model_class, "objects", None)
        if manager is not None:
            return manager

        raise SharingValidationError(
            SharingErrorMessage.NOT_FOUND,
            SharingErrorCode.NOT_FOUND,
        )

    @staticmethod
    def _get_content_type(entity_type: str) -> ContentType:
        """
        Resolve a string entity type label to a Django ContentType.

        Args:
            entity_type: One of 'conversation', 'workflow', 'prompt'.

        Returns:
            The corresponding ContentType object.

        Raises:
            SharingValidationError: If the entity type is not recognized.
        """
        mapping = SHAREABLE_MODELS.get(entity_type)
        if not mapping:
            raise SharingValidationError(
                SharingErrorMessage.INVALID_ENTITY_TYPE,
                SharingErrorCode.INVALID_ENTITY_TYPE,
            )
        app_label, model_name = mapping
        return ContentType.objects.get(app_label=app_label, model=model_name)

    @staticmethod
    def _get_entity(content_type: ContentType, object_id: str):
        """
        Retrieve the actual entity object. Uses active_objects if available,
        otherwise falls back to objects manager.

        For Conversation entities, looks up by the `conversation_id` field.
        For all other entities, looks up by integer PK.

        Returns:
            The entity instance.

        Raises:
            SharingValidationError: If the entity does not exist.
        """
        model_class = content_type.model_class()
        manager = SharingService._get_model_manager(model_class)
        try:
            if content_type.model == "conversation":
                return manager.get(conversation_id=object_id)
            return manager.get(pk=int(object_id))
        except (model_class.DoesNotExist, ValueError):
            raise SharingValidationError(
                SharingErrorMessage.NOT_FOUND,
                SharingErrorCode.NOT_FOUND,
            )

    @staticmethod
    def _get_entity_title(entity) -> str:
        """Extract a human-readable title from a shareable entity."""
        return getattr(entity, "title", None) or str(entity)

    @staticmethod
    def origin_of_copy(source, new_owner: User) -> Optional[User]:
        """Who a copy came from, for its ``forked_from_user``.

        A duplicate of something received keeps the origin it already had.
        """
        if source.user_id == new_owner.id:
            return source.forked_from_user
        return source.user

    @staticmethod
    def _is_forwarded_copy(entity_type: str, entity) -> bool:
        """Return True when an item originated from another user."""
        if entity_type == "conversation":
            return entity.file_owner_id is not None
        return entity.forked_from_user_id is not None

    @staticmethod
    def share_item(
        entity_type: str,
        object_id: str,
        emails: List[str],
        shared_by: User,
        message: str = "",
    ) -> ShareResult:
        """
        Share an item with multiple users by email.

        Args:
            entity_type: One of 'conversation', 'workflow', 'prompt'.
            object_id: Primary key of the entity.
            emails: List of recipient email addresses.
            shared_by: The user performing the share.
            message: Optional message to include.

        Returns:
            ShareResult with lists of successes and failures.

        Raises:
            SharingValidationError: If the entity type is invalid or entity not found.
        """
        content_type = SharingService._get_content_type(entity_type)
        entity = SharingService._get_entity(content_type, object_id)

        # Validate ownership
        entity_owner = getattr(entity, "user", None)
        if entity_owner is None or entity_owner != shared_by:
            raise SharingValidationError(
                SharingErrorMessage.PERMISSION_DENIED,
                SharingErrorCode.PERMISSION_DENIED,
            )

        if SharingService._is_forwarded_copy(entity_type, entity):
            raise SharingValidationError(
                SharingErrorMessage.FORWARDED_SHARE_NOT_ALLOWED,
                SharingErrorCode.FORWARDED_SHARE_NOT_ALLOWED,
            )

        entity_title = SharingService._get_entity_title(entity)
        successes: List[ShareSuccess] = []
        failures: List[ShareFailure] = []

        for email in emails:
            email = email.strip().lower()

            # Reject self-sharing
            if email == shared_by.email.lower():
                failures.append(ShareFailure(
                    email=email,
                    reason=SharingErrorMessage.SELF_SHARE,
                ))
                continue

            # Look up recipient
            try:
                recipient = User.objects.get(email__iexact=email, is_active=True)
            except User.DoesNotExist:
                failures.append(ShareFailure(
                    email=email,
                    reason=SharingErrorMessage.USER_NOT_FOUND,
                ))
                continue

            # Create or update the share
            try:
                with transaction.atomic():
                    shared_item, _ = SharedItem.objects.update_or_create(
                        content_type=content_type,
                        object_id=object_id,
                        shared_with=recipient,
                        defaults={
                            "shared_by": shared_by,
                            "message": message,
                            "is_active": True,
                            "is_deleted": False,
                        },
                    )
                successes.append(ShareSuccess(id=shared_item.id, email=email))

                SharingService._tell(
                    [recipient.pk], shared_by, entity_type, entity_title, message
                )
            except IntegrityError:
                logger.exception(
                    "Failed to create share for %s on %s #%s",
                    email, entity_type, object_id,
                )
                failures.append(ShareFailure(
                    email=email,
                    reason="An unexpected error occurred.",
                ))

        if successes and entity_type == "conversation":
            share_group_files(entity)

        return ShareResult(shared=successes, failed=failures)

    @staticmethod
    def share_with_access_code_group(
        entity_type: str,
        object_id: str,
        shared_by: User,
        message: str = "",
    ) -> SharedItem:
        """
        Share an item with all users belonging to the same access code group
        as the sharing user.

        Args:
            entity_type: One of 'conversation', 'workflow', 'prompt'.
            object_id: Primary key of the entity.
            shared_by: The user performing the share.
            message: Optional message to include.

        Returns:
            The created or updated SharedItem (group share record).

        Raises:
            SharingValidationError: If the user has no access code group, the
                entity type is invalid, the entity is not found, or the user
                is not the owner.
        """
        if not shared_by.access_code_group_id:
            raise SharingValidationError(
                "You are not part of an access code group.",
                SharingErrorCode.PERMISSION_DENIED,
            )

        content_type = SharingService._get_content_type(entity_type)
        entity = SharingService._get_entity(content_type, object_id)

        entity_owner = getattr(entity, "user", None)
        if entity_owner is None or entity_owner != shared_by:
            raise SharingValidationError(
                SharingErrorMessage.PERMISSION_DENIED,
                SharingErrorCode.PERMISSION_DENIED,
            )

        if SharingService._is_forwarded_copy(entity_type, entity):
            raise SharingValidationError(
                SharingErrorMessage.FORWARDED_SHARE_NOT_ALLOWED,
                SharingErrorCode.FORWARDED_SHARE_NOT_ALLOWED,
            )

        with transaction.atomic():
            is_new = not SharedItem.active_objects.filter(
                content_type=content_type,
                object_id=object_id,
                shared_with_group=shared_by.access_code_group,
            ).exists()
            shared_item, _ = SharedItem.objects.update_or_create(
                content_type=content_type,
                object_id=object_id,
                shared_with_group=shared_by.access_code_group,
                defaults={
                    "shared_by": shared_by,
                    "shared_with": None,
                    "message": message,
                    "is_active": True,
                    "is_deleted": False,
                },
            )
            if entity_type == "conversation":
                share_group_files(entity)

        if is_new:
            group = User.objects.filter(
                access_code_group=shared_by.access_code_group, is_active=True
            )
            SharingService._tell(
                list(group.exclude(pk=shared_by.pk).values_list("pk", flat=True)),
                shared_by,
                entity_type,
                SharingService._get_entity_title(entity),
                message,
            )
        return shared_item

    @staticmethod
    def revoke_share(share_id: int, user: User) -> None:
        """
        Revoke a specific share. Only the user who shared it can revoke.

        Args:
            share_id: Primary key of the SharedItem.
            user: The requesting user.

        Raises:
            SharingValidationError: If the share is not found or user lacks permission.
        """
        try:
            shared_item = SharedItem.active_objects.get(pk=share_id)
        except SharedItem.DoesNotExist:
            raise SharingValidationError(
                SharingErrorMessage.NOT_FOUND,
                SharingErrorCode.NOT_FOUND,
            )

        if shared_item.shared_by != user:
            raise SharingValidationError(
                SharingErrorMessage.PERMISSION_DENIED,
                SharingErrorCode.PERMISSION_DENIED,
            )

        shared_item.soft_delete()

    @staticmethod
    def forget_item(entity_type: str, object_id) -> None:
        """Drop every share of an item that no longer exists."""
        SharedItem.objects.filter(
            content_type=SharingService._get_content_type(entity_type),
            object_id=str(object_id),
        ).delete()

    @staticmethod
    def get_shared_with_me(
        user: User,
        entity_type: Optional[str] = None,
    ) -> QuerySet:
        """
        Get all items shared with a user, optionally filtered by entity type.

        Includes both direct (individual) shares and access code group shares
        where the user belongs to the target group.

        Args:
            user: The recipient user.
            entity_type: Optional filter ('conversation', 'workflow', 'prompt').

        Returns:
            QuerySet of SharedItem instances.
        """
        q = Q(shared_with=user)
        if user.access_code_group_id:
            q |= Q(shared_with_group=user.access_code_group)

        qs = (
            SharedItem.active_objects.filter(q)
            .exclude(shared_by=user)
            .select_related("content_type", "shared_by", "shared_with_group")
        )

        if entity_type:
            content_type = SharingService._get_content_type(entity_type)
            qs = qs.filter(content_type=content_type)

        return qs.order_by("-created_at")

    @staticmethod
    def get_shared_by_me(
        user: User,
        entity_type: Optional[str] = None,
    ) -> QuerySet:
        """
        Get all items shared by a user, optionally filtered by entity type.

        Args:
            user: The sharer.
            entity_type: Optional filter.

        Returns:
            QuerySet of SharedItem instances.
        """
        qs = SharedItem.active_objects.filter(
            shared_by=user,
        ).select_related("content_type", "shared_with", "shared_with_group")

        if entity_type:
            content_type = SharingService._get_content_type(entity_type)
            qs = qs.filter(content_type=content_type)

        return qs.order_by("-created_at")

    @staticmethod
    def get_recipients(
        entity_type: str,
        object_id: str,
        user: User,
    ) -> QuerySet:
        """
        Get all users an item is shared with. Only the owner can call this.

        Args:
            entity_type: The entity type string.
            object_id: Primary key of the entity.
            user: The requesting user (must be the owner).

        Returns:
            QuerySet of SharedItem instances for the given entity.

        Raises:
            SharingValidationError: If entity not found or user is not the owner.
        """
        content_type = SharingService._get_content_type(entity_type)
        entity = SharingService._get_entity(content_type, object_id)

        entity_owner = getattr(entity, "user", None)
        if entity_owner is None or entity_owner != user:
            raise SharingValidationError(
                SharingErrorMessage.PERMISSION_DENIED,
                SharingErrorCode.PERMISSION_DENIED,
            )

        return SharedItem.active_objects.filter(
            content_type=content_type,
            object_id=object_id,
        ).select_related("shared_with", "shared_with_group").order_by("-created_at")

    @staticmethod
    def can_access(user: User, entity_type: str, object_id) -> bool:
        """
        Check if a user has access to an item via direct sharing.

        Args:
            user: The user to check.
            entity_type: The entity type string.
            object_id: Primary key of the entity.

        Returns:
            True if the item is shared with the user, which takes an account.
        """
        if not user.is_authenticated:
            return False
        try:
            content_type = SharingService._get_content_type(entity_type)
        except SharingValidationError:
            return False

        q = Q(shared_with=user)
        if user.access_code_group_id:
            q |= Q(shared_with_group=user.access_code_group)

        return SharedItem.active_objects.filter(
            q,
            content_type=content_type,
            object_id=str(object_id),
        ).exists()

    @staticmethod
    def _tell(
        recipient_ids: Iterable[int],
        shared_by: User,
        entity_type: str,
        entity_title: str,
        message: str,
    ) -> None:
        """Tell people that something was shared with them."""
        entity_label = entity_type.replace("_", " ").title()
        announce(
            notify_all,
            recipient_ids,
            title=f"{shared_by.email} shared a {entity_label} with you",
            message=message or f'"{entity_title}" has been shared with you.',
            category=NotificationCategory.INFO,
            path=SHARED_ITEMS_PATHS[entity_type],
        )
