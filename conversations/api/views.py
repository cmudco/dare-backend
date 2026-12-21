# fmt: off
import base64
import json
import logging
import os
import tempfile
from decimal import Decimal
from urllib.parse import quote

import markdown
import weasyprint
from django.conf import settings
from django.db import transaction
from django.db.models import Count, OuterRef, Prefetch, Q, Subquery
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils import timezone
from rest_framework import generics, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotAuthenticated, NotFound, PermissionDenied
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from agents.services.agent_service import apply_agent
from assessments.services.lock import scope_to_running_assessment
from assessments.services.participation import running_assessment_for
from conversations.api.content_negotiation import ArtifactDownloadContentNegotiation
from conversations.api.internal_views import HasInternalKey
from conversations.api.mixins import ConversationSharingMixin
from conversations.constants import (
    SOCRATIC_HISTORY_LIMIT,
    ArtifactStatus,
    ArtifactType,
    SharingErrorCode,
    SharingErrorMessage,
)
from conversations.exceptions import SharingAPIException
from conversations.models import (
    LLM,
    Artifact,
    Conversation,
    ConversationSummary,
    Feedback,
    Message,
    ModelCardData,
    Snippet,
)
from conversations.services.artifact_service import open_snippet_artifact
from conversations.services.chat_attachment_service import (
    InvalidChatAttachment,
    attach_chat_files,
)
from conversations.services.conversation_preference_service import (
    ConversationPreferenceError,
    ConversationPreferenceService,
)
from conversations.services.export_images import image_data_urls
from conversations.services.llm_deletion_service import (
    LLMDeletionConflictError,
    LLMDeletionError,
    LLMDeletionOptions,
    LLMDeletionService,
)
from conversations.services.llm_filter_service import (
    filter_for_active_wallet,
    filter_for_bot,
    parse_scope,
)
from conversations.services.message_query_service import (
    message_file_prefetches,
    messages_for_display,
)
from conversations.services.sharing_service import (
    ConversationSharingService,
    SharingValidationError,
)
from conversations.services.turn_files import conversation_files
from core.services.sb_client import SocraticBooksClient
from dare_tools.services.artifact_pdf_generator import (
    generate_docx_pdf_bytes,
    generate_pptx_pdf_bytes,
)
from dare_tools.services.pptx_generator import generate_pptx_bytes
from feature_flags.permissions import IsRagEnabled
from projects.services.project_service import start_chat_in_project
from sharing.services.sharing_service import SharingService
from users.constants import AuthSourceChoice
from users.utils import detect_platform_from_request

from .serializers import (
    ApplyAgentSerializer,
    ArtifactCheckpointSerializer,
    ArtifactListSerializer,
    ArtifactSerializer,
    ChatAttachmentRequestSerializer,
    ChatAttachmentResponseSerializer,
    ConversationSerializer,
    ConversationSummarySerializer,
    FeedbackSerializer,
    LLMDeletionOptionsSerializer,
    LLMSerializer,
    MessageSerializer,
    ModelCardDataListSerializer,
    ModelCardDataSerializer,
    SnippetArtifactRequestSerializer,
)

# fmt: on

logger = logging.getLogger(__name__)

MESSAGE_REACTION_FIELDS = frozenset(
    {"feedback_type", "feedback_text", "feedback_source"}
)
BOT_LINK_FIELDS = frozenset({"bot_id", "access_code"})


class ConversationViewSet(ConversationSharingMixin, viewsets.ModelViewSet):
    """Endpoint for listing, retrieving, creating and updating chat conversations."""

    serializer_class = ConversationSerializer
    permission_classes = [AllowAny]  # Allow both authenticated and anonymous access
    lookup_field = "conversation_id"

    @staticmethod
    def _annotate_fallback_llm(queryset):
        """Annotate the model the conversation last used, from its messages.

        The conversation's own `selected_model` was historically not
        updated when users sent messages, so older conversations read
        back as null and the UI re-prompts for a model. Every Message
        still records what answered it: `_fallback_llm_id` is the most
        recent DARE model, and `_last_litellm_key_id` /
        `_last_litellm_model` are set when the most recent answer came
        through a LiteLLM key, which has no LLM row to point at.
        `_last_ensemble_signature` is set when it came from a panel or
        council, so the chat can reopen on that line-up.
        """
        messages = Message.active_objects.filter(conversation=OuterRef("pk"))
        latest_llm = (
            messages.filter(llm__isnull=False)
            .order_by("-created_at")
            .values("llm_id")[:1]
        )
        latest_answer = messages.filter(
            Q(llm__isnull=False) | Q(litellm_key__isnull=False)
        ).order_by("-created_at")
        return queryset.annotate(
            _fallback_llm_id=Subquery(latest_llm),
            _last_litellm_key_id=Subquery(latest_answer.values("litellm_key_id")[:1]),
            _last_litellm_model=Subquery(
                latest_answer.values("litellm_model_name")[:1]
            ),
            _last_ensemble_signature=Subquery(
                latest_answer.values("workflow_run__workflow__ensemble_signature")[:1]
            ),
        )

    @staticmethod
    def _with_list_relations(queryset):
        """Everything ConversationSerializer reads per row, loaded up front."""
        return queryset.select_related(
            "selected_model",
            "prompt",
            "prompt__user",
            "prompt__published",
            "user",
            "selected_agent",
            "project",
        ).prefetch_related("selected_mcp_servers", "selected_dare_tools")

    def get_queryset(self):
        platform_source = detect_platform_from_request(self.request)

        # Shared conversations: published by other users
        shared = self.request.query_params.get("shared", None)
        if shared == "true":
            if (
                hasattr(self.request, "user")
                and self.request.user
                and self.request.user.is_authenticated
            ):
                queryset = Conversation.active_objects.filter(
                    is_published=True, source=platform_source
                ).exclude(user=self.request.user)
            else:
                queryset = Conversation.active_objects.filter(
                    is_published=True, source=platform_source
                )
            return self._annotate_fallback_llm(
                self._with_list_relations(self._within_assessment(queryset))
            ).order_by("-published_at")

        anonymous_session_id = self.request.query_params.get(
            "anonymous_session_id", None
        )

        if anonymous_session_id:
            queryset = Conversation.active_objects.filter(
                anonymous_session_id=anonymous_session_id, source=platform_source
            )
        else:
            if (
                hasattr(self.request, "user")
                and self.request.user
                and hasattr(self.request.user, "is_authenticated")
                and self.request.user.is_authenticated
            ):
                queryset = Conversation.active_objects.filter(
                    user=self.request.user, source=platform_source
                )
            else:
                queryset = Conversation.active_objects.none()

        bot_id = self.request.query_params.get("bot_id", None)
        if bot_id is not None:
            queryset = queryset.filter(bot_id=bot_id)

        project = self.request.query_params.get("project", None)
        if project is not None:
            if not project.isdigit():
                return Conversation.active_objects.none()
            queryset = queryset.filter(project_id=int(project))

        return self._annotate_fallback_llm(
            self._with_list_relations(self._within_assessment(queryset))
        ).order_by("sort_order", "-created_at")

    def _within_assessment(self, queryset):
        """During the requester's assessment, only that assessment's chats exist."""
        user = self.request.user
        if not user.is_authenticated:
            return queryset
        return scope_to_running_assessment(queryset, user)

    def perform_destroy(self, instance):
        # An assessment chat is its instructor's record: deleting only hides it.
        if instance.assessment_id:
            instance.soft_delete()
        else:
            instance.delete()

    def _check_bot_link(self, serializer):
        """Socratic Books knows who may use a bot, so only it links a chat to one."""
        if (
            serializer.validated_data.keys() & BOT_LINK_FIELDS
            and not HasInternalKey().has_permission(self.request, self)
        ):
            raise PermissionDenied("Open this bot in Socratic Books to chat with it.")

    def perform_update(self, serializer):
        self._check_bot_link(serializer)
        serializer.save()

    def perform_create(self, serializer):
        self._check_bot_link(serializer)
        platform_source = detect_platform_from_request(self.request)
        # For public bots, user can be null
        user = None
        if (
            hasattr(self.request, "user")
            and self.request.user
            and self.request.user.is_authenticated
        ):
            user = self.request.user
        if user is None and serializer.validated_data.get("bot_id") is None:
            raise NotAuthenticated()
        extra = {}
        if platform_source == AuthSourceChoice.SOCRATIC_BOTS:
            extra["history_limit"] = SOCRATIC_HISTORY_LIMIT
        elif user:
            # Only DARE chats run under an assessment's rules, so only they join it.
            extra["assessment"] = running_assessment_for(user)
        serializer.save(user=user, source=platform_source, **extra)
        if user and hasattr(user, "default_prompt") and user.default_prompt:
            serializer.instance.prompt = user.default_prompt
            serializer.instance.save()
        if serializer.instance.project_id:
            start_chat_in_project(serializer.instance)

    @action(detail=False, methods=["patch"], url_path="update-sort-order")
    def update_sort_order(self, request):
        """
        Update the sort order of multiple conversations.
        Expected payload: [{"conversation_id": "ABC123", "sort_order": 1}, ...]
        """
        try:
            updates = request.data
            if not isinstance(updates, list):
                return Response(
                    {"error": "Expected a list of conversation updates"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            conversation_ids = [update.get("conversation_id") for update in updates]
            conversations = Conversation.active_objects.filter(
                user=request.user, conversation_id__in=conversation_ids
            )

            conversation_map = {conv.conversation_id: conv for conv in conversations}

            for update in updates:
                conversation_id = update.get("conversation_id")
                sort_order = update.get("sort_order")

                if conversation_id in conversation_map and sort_order is not None:
                    conversation_map[conversation_id].sort_order = sort_order
                    conversation_map[conversation_id].save(update_fields=["sort_order"])

            return Response(status=status.HTTP_204_NO_CONTENT)

        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["post"], url_path="bulk-delete")
    def bulk_delete(self, request):
        """
        Bulk delete multiple conversations using DRF's built-in delete method for each conversation.
        Expected payload: {"conversation_ids": ["ABC123", "DEF456", ...]}
        """
        conversation_ids = request.data.get("conversation_ids", [])

        if not conversation_ids:
            return Response(
                {"error": "No conversation IDs provided."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not isinstance(conversation_ids, list):
            return Response(
                {"error": "conversation_ids must be a list."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        conversations = Conversation.active_objects.filter(
            conversation_id__in=conversation_ids, user=request.user
        )

        if not conversations.exists():
            return Response(
                {"error": "No valid conversations found to delete."},
                status=status.HTTP_404_NOT_FOUND,
            )

        deleted_conversations = []
        failed_conversations = []

        for conversation in conversations:
            try:
                conversation_data = {
                    "conversation_id": conversation.conversation_id,
                    "title": conversation.title,
                }
                self.perform_destroy(conversation)
                deleted_conversations.append(conversation_data)
            except Exception as e:
                logger.error(
                    f"Error deleting conversation ID {conversation.conversation_id}: {str(e)}"
                )
                failed_conversations.append(
                    {"conversation_id": conversation.conversation_id, "error": str(e)}
                )

        response_data = {
            "status": "Bulk delete completed",
            "deleted_count": len(deleted_conversations),
            "failed_count": len(failed_conversations),
            "requested_count": len(conversation_ids),
        }

        if failed_conversations:
            response_data["failed_conversations"] = failed_conversations

        return Response(response_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="clone")
    def clone_conversation(self, request, conversation_id=None):
        """
        Clone a conversation with all its messages, files, tags, and snippets.
        Simply clones everything - no options needed.
        """
        try:
            with transaction.atomic():
                instance = self.get_object()

                # Use the model's built-in clone method
                cloned_conversation = instance.clone()

                # Prepare response data
                serializer = self.get_serializer(cloned_conversation)
                return Response(serializer.data, status=status.HTTP_201_CREATED)

        except Exception as e:

            logger.error(f"Error cloning conversation {conversation_id}: {str(e)}")
            return Response(
                {"error": f"Failed to clone conversation: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def retrieve(self, request, *args, **kwargs):
        """
        Override retrieve to allow fetching published conversations
        even if the user is not the owner.
        """
        try:
            instance = self.get_object()
        except (Http404, NotFound):
            # Fallback: allow published or directly shared conversations
            conversation_id = kwargs.get("conversation_id") or self.kwargs.get(
                "conversation_id"
            )
            instance = self._annotate_fallback_llm(
                self._within_assessment(Conversation.active_objects)
                .filter(conversation_id=conversation_id)
                .select_related("selected_model", "prompt", "user")
            ).first()
            if not instance:
                raise NotFound("Conversation not found")
            if not instance.is_published and not SharingService.can_access(
                request.user,
                "conversation",
                conversation_id,
            ):
                raise NotFound("Conversation not found")
        self._heal_selected_model_if_owner(instance, request.user)
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    @staticmethod
    def _heal_selected_model_if_owner(conversation: Conversation, user) -> None:
        """Align `selected_model` with the latest message's llm for the owner.

        Serialization already uses the annotated `_fallback_llm_id`, so the UI
        works without this. But internal code paths (e.g.
        `get_conversation_default_descriptor`) still read `selected_model` directly —
        they'd pick `LLM.objects.first()` for null rows or the stale value
        when the user switched models mid-conversation. One-time write per
        conversation whose stored value drifted; non-owners never mutate the row.
        """
        fallback_llm_id = getattr(conversation, "_fallback_llm_id", None)
        if not fallback_llm_id:
            return
        if conversation.selected_model_id == fallback_llm_id:
            return
        if not (user and user.is_authenticated and conversation.user_id == user.id):
            return
        conversation.selected_model_id = fallback_llm_id
        conversation.save(update_fields=["selected_model"])

    @action(detail=True, methods=["post"], url_path="publish")
    def publish_conversation(self, request, conversation_id=None):
        """
        Toggle the published status of a conversation.
        Only the owner can publish/unpublish.
        """
        return self.handle_sharing_operation(
            lambda: ConversationSharingService.toggle_publish(
                self.get_object(), request.user
            )
        )

    @action(detail=True, methods=["post"], url_path="fork")
    def fork_conversation(self, request, conversation_id=None):
        """
        Fork a published conversation for the current user.
        Creates a clone owned by the requesting user.
        """
        return self.handle_sharing_operation(
            lambda: ConversationSharingService.fork(conversation_id, request.user),
            success_status=status.HTTP_201_CREATED,
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="favorite",
        permission_classes=[IsAuthenticated],
    )
    def toggle_favorite(self, request, conversation_id=None):
        """Toggle the favorite flag for an owned conversation."""
        conversation = self.get_object()

        try:
            updated_conversation = ConversationPreferenceService.toggle_favorite(
                conversation,
                request.user,
            )
        except ConversationPreferenceError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = self.get_serializer(updated_conversation)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(
        detail=True,
        methods=["post"],
        url_path="apply-agent",
        permission_classes=[IsAuthenticated],
    )
    def apply_agent(self, request, conversation_id=None):
        """Give the chat an agent's whole setup, or detach it with `agent: null`."""
        conversation = self.get_object()
        serializer = ApplyAgentSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)
        apply_agent(conversation, serializer.validated_data["agent"])
        return Response(
            self.get_serializer(self.get_queryset().get(pk=conversation.pk)).data
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="files",
        permission_classes=[IsAuthenticated, IsRagEnabled],
    )
    def attach_files(self, request, conversation_id=None):
        """Store dropped documents unindexed and read them in full in this chat."""
        conversation = get_object_or_404(
            Conversation.active_objects,
            conversation_id=conversation_id,
            user=request.user,
        )
        payload = ChatAttachmentRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            files = attach_chat_files(conversation, payload.validated_data["files"])
        except InvalidChatAttachment as error:
            return Response({"error": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        response = ChatAttachmentResponseSerializer(
            {"files": files, "selected_file_ids": conversation.selected_file_ids},
            context=self.get_serializer_context(),
        )
        return Response(response.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="messages")
    def list_messages(self, request, conversation_id=None):
        """
        List messages for a conversation.
        Allows access if user is the owner or the conversation is published.
        Used for read-only message loading of shared conversations.
        """
        conversation = (
            self._within_assessment(Conversation.active_objects)
            .filter(conversation_id=conversation_id)
            .first()
        )

        if not conversation:
            raise SharingAPIException(
                SharingValidationError(
                    SharingErrorMessage.CONVERSATION_NOT_FOUND,
                    SharingErrorCode.NOT_FOUND,
                )
            )

        if not ConversationSharingService.can_view_messages(conversation, request.user):
            raise SharingAPIException(
                SharingValidationError(
                    SharingErrorMessage.PERMISSION_DENIED,
                    SharingErrorCode.PERMISSION_DENIED,
                )
            )

        messages = messages_for_display(conversation).order_by("created_at")

        serializer = MessageSerializer(
            messages, many=True, context={"request": request}
        )
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="artifacts")
    def list_artifacts(self, request, conversation_id=None):
        """
        List all artifacts for a conversation.

        Query params:
        - status: Filter by artifact status (planning, generating, paused, completed, error)
        - artifact_type: Filter by type (document, code, diagram)
        """
        conversation = self.get_object()

        queryset = (
            Artifact.active_objects.filter(conversation=conversation)
            .select_related("conversation", "message")
            .order_by("-created_at")
        )

        # Optional status filter
        status_filter = request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Optional type filter
        type_filter = request.query_params.get("artifact_type")
        if type_filter:
            queryset = queryset.filter(artifact_type=type_filter)

        serializer = ArtifactListSerializer(queryset, many=True)
        return Response(serializer.data)

    @list_artifacts.mapping.post
    def create_snippet_artifact(self, request, conversation_id=None):
        """Open a message code block as an artifact (idempotent per block)."""
        conversation = self.get_object()
        if conversation.user_id != request.user.id:
            raise NotFound()

        payload = SnippetArtifactRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data

        message = get_object_or_404(
            Message.active_objects, id=data["message_id"], conversation=conversation
        )
        artifact, created = open_snippet_artifact(
            message=message,
            language=data["language"],
            content=data["content"],
        )
        return Response(
            ArtifactSerializer(artifact).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=["get"], url_path="artifacts/(?P<artifact_id>[^/.]+)")
    def artifact_detail(self, request, conversation_id=None, artifact_id=None):
        """Get detailed information about a specific artifact."""
        conversation = self.get_object()

        try:
            artifact = Artifact.active_objects.get(
                id=artifact_id, conversation=conversation
            )
        except Artifact.DoesNotExist:
            # Diagnose *why* the scoped lookup failed so 404s are not opaque.
            # The UI is handed this id by MessageSerializer.get_artifactId, so a
            # 404 here means the id exists somewhere the conversation-scoped query
            # can't reach. Distinguish the cases for debugging.
            row = Artifact._base_manager.filter(id=artifact_id).first()
            if row is None:
                reason = "no artifact row with this id exists"
            elif row.conversation_id != conversation.id:
                reason = (
                    f"artifact belongs to conversation_id={row.conversation_id} "
                    f"(conversation_code={getattr(row.conversation, 'conversation_id', '?')}), "
                    f"but was requested under conversation_code={conversation.conversation_id} "
                    f"(id={conversation.id}); "
                    f"artifact_group_id={row.artifact_group_id}, version={row.version}, "
                    f"message_id={row.message_id}, parent_artifact_id={row.parent_artifact_id}"
                )
            elif row.is_deleted or not row.is_active:
                reason = (
                    f"artifact is filtered out (is_active={row.is_active}, "
                    f"is_deleted={row.is_deleted})"
                )
            else:
                reason = "unknown (row matches scope but get() raised DoesNotExist)"
            logger.warning(
                "artifact_detail 404: artifact_id=%s conversation_code=%s "
                "conversation_id=%s user_id=%s reason: %s",
                artifact_id,
                conversation.conversation_id,
                conversation.id,
                getattr(request.user, "id", None),
                reason,
            )
            return Response(
                {"error": "Artifact not found"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = ArtifactSerializer(artifact)
        return Response(serializer.data)

    @action(
        detail=True,
        methods=["get"],
        url_path="artifacts/(?P<artifact_id>[^/.]+)/download",
        content_negotiation_class=ArtifactDownloadContentNegotiation,
    )
    def artifact_download(self, request, conversation_id=None, artifact_id=None):
        """Download a generated file for a specific artifact."""
        conversation = self.get_object()

        artifact = Artifact._base_manager.filter(
            id=artifact_id, conversation=conversation
        ).first()
        if not artifact or not artifact.is_active or artifact.is_deleted:
            return Response(
                {"error": "Artifact not found"}, status=status.HTTP_404_NOT_FOUND
            )

        return _build_artifact_download_response(request, artifact, artifact_id)

    @action(
        detail=True,
        methods=["get"],
        url_path="artifacts/(?P<artifact_id>[^/.]+)/checkpoints",
    )
    def artifact_checkpoints(self, request, conversation_id=None, artifact_id=None):
        """Get all checkpoints for an artifact."""
        conversation = self.get_object()

        try:
            artifact = Artifact.active_objects.get(
                id=artifact_id, conversation=conversation
            )
        except Artifact.DoesNotExist:
            return Response(
                {"error": "Artifact not found"}, status=status.HTTP_404_NOT_FOUND
            )

        checkpoints = artifact.checkpoints.order_by("-created_at")
        serializer = ArtifactCheckpointSerializer(checkpoints, many=True)
        return Response(serializer.data)

    @action(
        detail=True,
        methods=["get"],
        url_path="artifacts/(?P<artifact_id>[^/.]+)/versions",
    )
    def artifact_versions(self, request, conversation_id=None, artifact_id=None):
        """
        Get version history for an artifact.

        Returns all versions in the artifact's group, ordered by version number.
        """
        conversation = self.get_object()

        try:
            artifact = Artifact.active_objects.get(
                id=artifact_id, conversation=conversation
            )
        except Artifact.DoesNotExist:
            return Response(
                {"error": "Artifact not found"}, status=status.HTTP_404_NOT_FOUND
            )

        # Get all versions in this artifact's group
        if not artifact.artifact_group:
            # Single artifact with no group - just return itself
            versions = [artifact]
        else:
            versions = artifact.artifact_group.versions.filter(is_active=True).order_by(
                "version"
            )

        serializer = ArtifactListSerializer(versions, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="export-pdf")
    def export_pdf(self, request, conversation_id=None):
        """Export conversation history as a PDF."""
        try:
            conversation = self.get_object()

            # Get all messages in the conversation, ordered by creation date
            messages = (
                conversation.messages.filter(is_active=True, is_deleted=False)
                .select_related("llm")
                .prefetch_related(
                    Prefetch(
                        "files",
                        queryset=conversation_files(conversation).prefetch_related(
                            "tags"
                        ),
                    ),
                    "tags",
                    "snippets__file",
                    "web_search_sources",
                )
                .order_by("created_at")
            )

            # Convert markdown to HTML for each message
            processed_messages = []
            total_input_tokens = 0
            total_output_tokens = 0
            total_cost = Decimal("0.000000")
            models_counter = {}
            unique_files = {}
            unique_tags = set()

            for message in messages:
                processed_message = message
                # Convert markdown to HTML if the message contains markdown
                if message.message:
                    processed_message.message = markdown.markdown(
                        message.message,
                        extensions=[
                            "markdown.extensions.fenced_code",
                            "markdown.extensions.tables",
                            "markdown.extensions.nl2br",
                        ],
                    )

                # Aggregate usage metrics
                if message.input_tokens:
                    total_input_tokens += int(message.input_tokens)
                if message.output_tokens:
                    total_output_tokens += int(message.output_tokens)
                if message.cost:
                    try:
                        total_cost += Decimal(message.cost)
                    except Exception:
                        pass

                # Count models for AI messages
                if message.llm is not None and message.sender_type == 2:
                    key = message.llm_id
                    if key not in models_counter:
                        models_counter[key] = {
                            "name": message.llm.name,
                            "provider": message.llm.provider,
                            "identifier": message.llm.identifier,
                            "count": 0,
                        }
                    models_counter[key]["count"] += 1

                processed_message.export_images = image_data_urls(message.files.all())

                # Collect unique files
                for f in message.files.all():
                    unique_files[f.id] = f
                    # collect file tags as part of tag summary
                    for tg in (
                        getattr(f, "tags", []).all() if hasattr(f, "tags") else []
                    ):
                        unique_tags.add(tg.label)

                # Collect message tags
                for tag in message.tags.all():
                    unique_tags.add(tag.label)

                processed_messages.append(processed_message)

            # Prepare context for template
            context = {
                "conversation": conversation,
                "messages": processed_messages,
                "generated_at": timezone.now(),
                "user": conversation.user,
                # Aggregates / summary
                "total_input_tokens": total_input_tokens,
                "total_output_tokens": total_output_tokens,
                "total_cost": total_cost,
                "models_summary": list(models_counter.values()),
                "files_summary": list(unique_files.values()),
                "files_count": len(unique_files),
                "tags_summary": sorted(list(unique_tags)),
            }

            # Render HTML template
            html_content = render_to_string(
                "conversations/conversation_export.html", context
            )

            # Generate PDF
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_file:
                weasyprint.HTML(
                    string=html_content, base_url=request.build_absolute_uri("/")
                ).write_pdf(tmp_file.name)

                # Read PDF content
                with open(tmp_file.name, "rb") as pdf_file:
                    pdf_content = pdf_file.read()

                # Clean up temporary file
                os.unlink(tmp_file.name)

            # Generate filename
            safe_title = "".join(
                c
                for c in (conversation.title or "Conversation")
                if c.isalnum() or c in (" ", "-", "_")
            ).rstrip()
            filename = f"{safe_title}_{conversation.conversation_id}.pdf"

            # Create HTTP response
            response = HttpResponse(pdf_content, content_type="application/pdf")
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            response["Content-Length"] = len(pdf_content)

            return response

        except Exception as e:

            logger.error(
                f"Error exporting conversation {conversation_id} to PDF: {str(e)}"
            )
            return Response(
                {"error": f"Failed to export conversation: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ConversationSummaryViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only endpoint for the current user's per-conversation summaries."""

    serializer_class = ConversationSummarySerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            ConversationSummary.active_objects.filter(
                conversation__user=self.request.user
            )
            .select_related("conversation", "llm")
            .order_by("-updated_at", "-created_at")
        )


class MessageViewSet(viewsets.ModelViewSet):
    """Endpoint for creating/retrieving messages within a conversation."""

    serializer_class = MessageSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            scope_to_running_assessment(
                Message.active_objects.filter(conversation__user=self.request.user),
                self.request.user,
                field="conversation__assessment",
            )
            .select_related("llm", "conversation")
            .prefetch_related(*message_file_prefetches(), "tags", "web_search_sources")
        )

    def perform_create(self, serializer):
        self._keep_assessment_record(
            serializer.validated_data["conversation"], serializer.validated_data
        )
        serializer.save()

    def perform_update(self, serializer):
        self._keep_assessment_record(
            serializer.instance.conversation, serializer.validated_data
        )
        serializer.save()

    def perform_destroy(self, instance):
        if instance.conversation.assessment_id:
            instance.soft_delete()
        else:
            instance.delete()

    @staticmethod
    def _keep_assessment_record(conversation, changes) -> None:
        """An assessment chat is its instructor's record.

        Only the chat itself writes its messages; over REST they take a
        reaction and nothing else.
        """
        if conversation.assessment_id and changes.keys() - MESSAGE_REACTION_FIELDS:
            raise PermissionDenied("Messages in an assessment chat can't be changed.")

    @action(detail=True, methods=["post"], url_path="soft-delete")
    def soft_delete_message(self, request, pk=None):
        """
        Soft delete a message by setting is_deleted to True.
        This is a non-destructive operation that hides the message from conversation history.
        """
        try:
            message = self.get_object()

            message.soft_delete()

            return Response(
                {
                    "status": "Message soft deleted successfully",
                    "message_id": str(message.id),
                },
                status=status.HTTP_200_OK,
            )

        except Message.DoesNotExist:
            return Response(
                {"error": "Message not found"}, status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:

            logger.error(f"Error soft deleting message {pk}: {str(e)}")
            return Response(
                {"error": f"Failed to delete message: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ArtifactStatusView(APIView):
    """
    Update artifact status via REST API.

    Used for pause/resume when WebSocket is blocked by streaming.
    The generation loop polls the database after each section and will
    pick up the updated status.
    """

    permission_classes = [IsAuthenticated]

    def patch(self, request, artifact_id):
        """
        Update artifact status.

        Request body: {"status": "paused"|"generating"|"completed"|"error"}
        """
        new_status = request.data.get("status")

        # Validate status
        valid_statuses = [s.value for s in ArtifactStatus]
        if new_status not in valid_statuses:
            return Response(
                {"error": f"Invalid status. Must be one of: {valid_statuses}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get artifact
        artifact = get_object_or_404(Artifact.active_objects, id=artifact_id)

        # Verify user owns this artifact's host (conversation or workflow)
        if artifact.owner != request.user:
            return Response(
                {"error": "You do not have permission to modify this artifact"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Update status
        artifact.status = new_status
        artifact.save(update_fields=["status", "updated_at"])

        logger.info(
            f"Artifact {artifact_id} status updated to {new_status} via REST API"
        )

        return Response(
            {
                "id": artifact.id,
                "status": artifact.status,
                "currentSection": artifact.current_section,
                "estimatedSections": artifact.estimated_sections,
            }
        )


class ArtifactContentView(APIView):
    """
    Update artifact content via REST API.

    Used for direct manual editing of artifact content.
    Creates a new version to preserve history.
    """

    permission_classes = [IsAuthenticated]

    def patch(self, request, artifact_id):
        """
        Update artifact content by creating a new version.

        Request body: {"content": "new markdown content"}

        Returns the newly created artifact version.
        """

        new_content = request.data.get("content")
        if new_content is None:
            return Response(
                {"error": "Content field is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get artifact
        artifact = get_object_or_404(Artifact.active_objects, id=artifact_id)

        # Verify user owns this artifact's host (conversation or workflow)
        if artifact.owner != request.user:
            return Response(
                {"error": "You do not have permission to modify this artifact"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Branch from the newest version so editing an older one never
        # produces a duplicate version number.
        with transaction.atomic():
            latest = (
                Artifact.active_objects.select_for_update()
                .filter(artifact_group=artifact.artifact_group)
                .order_by("-version")
                .first()
                if artifact.artifact_group
                else None
            )
            new_artifact = (latest or artifact).create_new_version()
            new_artifact.content = new_content
            new_artifact.status = ArtifactStatus.COMPLETED
            new_artifact.save(update_fields=["content", "status", "updated_at"])

        logger.info(
            f"Artifact {artifact_id} content updated via manual edit, "
            f"created new version {new_artifact.id} (v{new_artifact.version})"
        )

        # Return the new artifact using the serializer
        serializer = ArtifactSerializer(new_artifact)
        return Response(serializer.data, status=status.HTTP_200_OK)


def _artifact_download_filename(artifact, extension: str) -> str:
    base = artifact.filename or artifact.title or "artifact"
    if "." in base:
        base = base.rsplit(".", 1)[0]
    safe_base = "".join(
        char for char in base if char.isalnum() or char in (" ", "-", "_")
    ).strip()
    return f"{safe_base or 'artifact'}.{extension}"


def _attachment_disposition(filename: str) -> str:
    ascii_filename = "".join(
        char if ord(char) < 128 and char not in {'"', "\\"} else "_"
        for char in filename
    )
    encoded_filename = quote(filename)
    return (
        f'attachment; filename="{ascii_filename}"; '
        f"filename*=UTF-8''{encoded_filename}"
    )


def _build_artifact_download_response(request, artifact, artifact_id):
    requested_format = (request.query_params.get("format") or "").lower().strip()

    if artifact.owner != request.user:
        return Response(
            {"error": "You do not have permission to download this artifact"},
            status=status.HTTP_403_FORBIDDEN,
        )

    if not requested_format:
        requested_format = (
            "pptx" if artifact.artifact_type == ArtifactType.PPTX else "pdf"
        )

    supported_formats = {
        ArtifactType.PPTX: {"pptx", "pdf"},
        ArtifactType.DOCX: {"pdf"},
        ArtifactType.PDF: {"pdf"},
    }
    allowed_formats = supported_formats.get(artifact.artifact_type, set())
    if requested_format not in allowed_formats:
        return Response(
            {
                "error": (
                    f"{requested_format or 'download'} download is not "
                    f"supported for {artifact.artifact_type}"
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        if artifact.artifact_type == ArtifactType.PDF:
            # PDF artifacts (e.g. quillmark documents) store the finished file
            # as a base64 data URI — decode, no regeneration step.
            _, _, encoded = artifact.content.partition("base64,")
            if not encoded:
                raise ValueError("PDF artifact content is not a base64 data URI")
            download_content = base64.b64decode(encoded)
            content_type = "application/pdf"
            filename = _artifact_download_filename(artifact, requested_format)
            response = HttpResponse(download_content, content_type=content_type)
            response["Content-Disposition"] = _attachment_disposition(filename)
            response["Content-Length"] = len(download_content)
            return response

        config = json.loads(artifact.content)
        if artifact.artifact_type == ArtifactType.PPTX and requested_format == "pptx":
            download_content = generate_pptx_bytes(config)
            content_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        elif artifact.artifact_type == ArtifactType.PPTX:
            download_content = generate_pptx_pdf_bytes(config)
            content_type = "application/pdf"
        else:
            download_content = generate_docx_pdf_bytes(config)
            content_type = "application/pdf"
    except Exception as e:
        logger.exception(
            f"Error generating {requested_format} artifact {artifact_id}: {e}"
        )
        return Response(
            {"error": f"Failed to generate {requested_format}: {str(e)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    filename = _artifact_download_filename(artifact, requested_format)
    response = HttpResponse(download_content, content_type=content_type)
    response["Content-Disposition"] = _attachment_disposition(filename)
    response["Content-Length"] = len(download_content)
    return response


class ArtifactDownloadView(APIView):
    """Download generated binary files for artifact-backed formats."""

    content_negotiation_class = ArtifactDownloadContentNegotiation
    permission_classes = [IsAuthenticated]

    def get(self, request, artifact_id):
        artifact = Artifact._base_manager.filter(id=artifact_id).first()

        if not artifact:
            logger.warning(
                f"Artifact download requested for missing artifact id={artifact_id}"
            )
            raise Http404

        if not artifact.is_active or artifact.is_deleted:
            logger.warning(
                "Artifact download requested for inactive/deleted artifact "
                f"id={artifact_id}, is_active={artifact.is_active}, "
                f"is_deleted={artifact.is_deleted}"
            )
            raise Http404

        return _build_artifact_download_response(request, artifact, artifact_id)


class LLMViewSet(viewsets.ModelViewSet):
    """Endpoint for listing available LLM models."""

    serializer_class = LLMSerializer
    permission_classes = [IsAuthenticated]
    queryset = LLM.objects.filter(is_active=True).order_by("tier", "name")

    def get_permissions(self):
        if self.action in {"create", "update", "partial_update", "destroy"}:
            return [IsAdminUser()]
        return super().get_permissions()

    def get_queryset(self):
        """
        Filter LLM models based on the user's Access Code Group -> Model Group mapping.
        Rules:
        - If the user has no access code group, return ALL models.
        - If the access code group has no model group (or is inactive), return ALL models.
        - Otherwise, return the allowed models from the group's model list.
        """
        return LLM.visible_for_user(self.request.user).order_by("tier", "name")

    def list(self, request, *args, **kwargs):
        """
        Standard list returns the access-code-group filtered catalog.

        When `?wallet_scope=active`, `?wallet_scope=bot:<id>` or
        `?wallet_scope=bot:new` is supplied,
        the response is wrapped as `{models: [...], wallet: {...}}` filtered
        by the wallet that will pay (per the wallet router). Legacy callers
        omitting the param get the historical flat list shape unchanged.
        """
        scope = parse_scope(request.query_params.get("wallet_scope"))
        if scope is None:
            return super().list(request, *args, **kwargs)

        base_qs = self.get_queryset()
        if scope.kind == "active":
            models, meta = filter_for_active_wallet(request.user, base_qs)
        else:  # scope.kind == "bot"; a bot being created is the caller's own
            config = (
                SocraticBooksClient.get_bot_billing_config(scope.bot_id)
                if scope.bot_id is not None
                else None
            )
            if scope.bot_id is not None and (
                config is None
                or config.owner_dare_user_id != getattr(request.user, "id", None)
            ):
                return Response(
                    {"detail": "Bot not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            models, meta = filter_for_bot(scope.bot_id, request.user, base_qs)

        # Uniform flat shape — every entry has a string ``id`` (DB-PK or
        # ``litellm:<key>:<model>``) opaque to the FE; the BE inverts it on
        # dispatch via ``parse_model_id``. The FE just renders & echoes back.
        return Response({"models": models, "wallet": meta.to_dict()})

    @action(detail=False, methods=["get"])
    def all_models(self, request):
        """
        Return all LLM models without filtering by user's groups.
        This is used for displaying model names in historical conversations.
        """
        queryset = LLM.objects.all().order_by("tier", "name")
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        """Preview or execute the same coordinated deletion used by admin."""
        instance = self.get_object()
        input_data = request.query_params.copy()
        input_data.update(request.data)
        options_serializer = LLMDeletionOptionsSerializer(data=input_data)
        options_serializer.is_valid(raise_exception=True)
        options_data = options_serializer.validated_data

        try:
            preview = LLMDeletionService.preview(instance)
        except LLMDeletionError as exc:
            return Response(
                {
                    "detail": str(exc),
                    "code": "model_dependency_check_unavailable",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if preview.has_dependents and not options_data["confirm"]:
            return Response(
                {
                    "warning": True,
                    "message": (
                        "This model is still used by editable resources. Review "
                        "the dependency list and confirm the deletion."
                    ),
                    "model_id": instance.id,
                    "model_name": instance.name,
                    "dependencies": preview.to_dict(),
                    "confirm_url": f"/api/llms/{instance.id}/?confirm=true",
                },
                status=status.HTTP_409_CONFLICT,
            )

        try:
            result = LLMDeletionService.delete(
                instance,
                LLMDeletionOptions(
                    send_notifications=options_data["notify_affected_users"],
                    custom_message=options_data["notification_message"],
                ),
            )
        except LLMDeletionConflictError as exc:
            return Response(
                {"detail": str(exc), "code": "model_deletion_conflict"},
                status=status.HTTP_409_CONFLICT,
            )
        except LLMDeletionError as exc:
            return Response(
                {"detail": str(exc), "code": "model_deletion_failed"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(result.to_dict(), status=status.HTTP_200_OK)


class FeedbackViewSet(mixins.CreateModelMixin, viewsets.GenericViewSet):
    """
    ViewSet for submitting general user feedback from the FAB widget.

    POST /api/conversations/feedback/
    """

    serializer_class = FeedbackSerializer
    permission_classes = [IsAuthenticated]
    queryset = Feedback.active_objects.all()

    def perform_create(self, serializer):
        """Save the feedback with the current user."""
        serializer.save(user=self.request.user)

        logger.info(
            f"Feedback submitted by {self.request.user.email}: "
            f"{serializer.data.get('emotion')} - {serializer.data.get('category')}"
        )


class ModelCardDataViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only endpoint for Model Card data."""

    queryset = ModelCardData.objects.all()
    permission_classes = [AllowAny]
    lookup_field = "slug"

    def get_serializer_class(self):
        if self.action == "list":
            return ModelCardDataListSerializer
        return ModelCardDataSerializer

    def get_object(self):
        slug = self.kwargs.get("slug")
        cards = ModelCardData.objects.prefetch_related("source_clusters__sources")

        # Try exact slug match first
        try:
            return cards.get(slug=slug)
        except ModelCardData.DoesNotExist:
            pass

        # Fallback: search name_variants
        for card in ModelCardData.objects.only("id", "name_variants"):
            if slug in [v.lower().replace(" ", "-") for v in card.name_variants]:
                return cards.get(pk=card.pk)

        raise NotFound("Model card not found")


class AnonymousConversationsView(APIView):
    """
    Endpoint to fetch anonymous conversations for a public bot.

    Used by SocraticBots backend to display anonymous public bot conversations.
    Requires JWT authentication (professor's token).

    Query params:
        bot_id (required): Socratic Bot ID to filter by

    Returns:
        List of anonymous conversations with conversationId, createdAt, messageCount, sessionId
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Get required bot_id param
        bot_id = request.query_params.get("bot_id")
        if not bot_id:
            return Response(
                {"error": "bot_id query parameter is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            bot_id = int(bot_id)
        except ValueError:
            return Response(
                {"error": "bot_id must be an integer"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Build queryset for anonymous SocraticBots conversations
        queryset = (
            Conversation.active_objects.filter(
                bot_id=bot_id,
                source="SocraticBots",
                user__isnull=True,  # Only anonymous conversations
                anonymous_session_id__isnull=False,
            )
            .annotate(message_count=Count("messages"))
            .order_by("-created_at")
        )

        # Build response data
        conversations = []
        for conv in queryset:
            conversations.append(
                {
                    "conversation_id": conv.conversation_id,
                    "title": conv.title
                    or f"Anonymous Session {conv.anonymous_session_id[:8]}",
                    "created_at": conv.created_at.isoformat(),
                    "message_count": conv.message_count,
                    "session_id": conv.anonymous_session_id,
                    "bot_id": conv.bot_id,
                }
            )

        return Response(
            {
                "conversations": conversations,
                "total_count": len(conversations),
            }
        )
