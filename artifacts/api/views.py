import base64
import json
import logging
from urllib.parse import quote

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
    ArtifactSerializer,
    SnippetArtifactRequestSerializer,
)
from artifacts.constants import ArtifactKind
from artifacts.domain.kinds import KINDS, file_name
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_version_sync,
    open_snippet_artifact,
)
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
        """List every version of a conversation's artifacts, newest first."""
        artifacts = self.get_object().artifacts.select_related("group")
        return Response(ArtifactSerializer(artifacts, many=True).data)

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
                    f"group_id={row.group_id}, version={row.version}, "
                    f"message_id={row.message_id}"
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

        serializer = ArtifactSerializer(artifact, context={"complete": True})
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

        return _download_response(request, artifact)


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

        # A browser may send Windows line endings, which no edit by a model would match.
        new_artifact = create_artifact_version_sync(
            artifact, content=new_content.replace("\r\n", "\n")
        )

        logger.info(
            f"Artifact {artifact_id} content updated via manual edit, "
            f"created new version {new_artifact.id} (v{new_artifact.version})"
        )

        # Return the new artifact using the serializer
        serializer = ArtifactSerializer(new_artifact)
        return Response(serializer.data, status=status.HTTP_200_OK)


def _decode_data_uri(content: str) -> bytes:
    """A PDF is kept as the finished file."""
    _, _, encoded = content.partition("base64,")
    if not encoded:
        raise ValueError("PDF artifact content is not a base64 data URI")
    return base64.b64decode(encoded)


# What each kind can be downloaded as, the usual one first, and how that file is made.
_DOWNLOADS = {
    ArtifactKind.PPTX: {
        ArtifactKind.PPTX: lambda content: generate_pptx_bytes(json.loads(content)),
        ArtifactKind.PDF: lambda content: generate_pptx_pdf_bytes(json.loads(content)),
    },
    ArtifactKind.DOCX: {
        ArtifactKind.PDF: lambda content: generate_docx_pdf_bytes(json.loads(content)),
    },
    ArtifactKind.PDF: {ArtifactKind.PDF: _decode_data_uri},
}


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


def _download_response(request, artifact):
    if artifact.owner != request.user:
        return Response(
            {"error": "You do not have permission to download this artifact"},
            status=status.HTTP_403_FORBIDDEN,
        )

    makers = _DOWNLOADS.get(artifact.kind, {})
    requested = (request.query_params.get("format") or "").lower().strip()
    file_kind = requested or next(iter(makers), ArtifactKind.PDF)
    if file_kind not in makers:
        return Response(
            {"error": f"{file_kind} download is not supported for {artifact.kind}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        file = makers[file_kind](artifact.content)
    except Exception as e:
        logger.exception(f"Error generating {file_kind} artifact {artifact.id}: {e}")
        return Response(
            {"error": f"Failed to generate {file_kind}: {str(e)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    response = HttpResponse(file, content_type=KINDS[file_kind].mime_type)
    response["Content-Disposition"] = _attachment_disposition(
        file_name(artifact.title, file_kind)
    )
    response["Content-Length"] = len(file)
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

        return _download_response(request, artifact)
