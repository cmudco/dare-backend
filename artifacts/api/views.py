import base64
import json
import logging
from urllib.parse import quote

from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from artifacts.api.content_negotiation import ArtifactDownloadContentNegotiation
from artifacts.api.serializers import (
    ArtifactListSerializer,
    ArtifactSerializer,
    SnippetArtifactRequestSerializer,
)
from artifacts.constants import ArtifactStatus, ArtifactType
from artifacts.models import Artifact
from artifacts.services.artifact_service import open_snippet_artifact
from artifacts.services.pdf_generator import (
    generate_docx_pdf_bytes,
    generate_pptx_pdf_bytes,
)
from assessments.services.lock import scope_to_running_assessment
from conversations.models import Message
from dare_tools.services.pptx_generator import generate_pptx_bytes

logger = logging.getLogger(__name__)


class ConversationArtifactsMixin:
    """A chat's artifacts, under ``/api/conversations/<id>/artifacts/``.

    The view set it is mixed into finds the chat (``get_object``) and decides who
    may open it.
    """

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


def _artifacts_within_assessment(queryset, user):
    """During the user's assessment, only artifacts of its chats exist."""
    return scope_to_running_assessment(queryset, user, field="conversation__assessment")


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
        artifact = get_object_or_404(
            _artifacts_within_assessment(Artifact.active_objects, request.user),
            id=artifact_id,
        )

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
        artifact = (
            _artifacts_within_assessment(Artifact._base_manager, request.user)
            .filter(id=artifact_id)
            .first()
        )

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
