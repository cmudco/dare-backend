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
    ArtifactContentRequestSerializer,
    ArtifactSerializer,
    SnippetArtifactRequestSerializer,
)
from artifacts.constants import ArtifactKind
from artifacts.domain.kinds import KINDS, file_name
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    edit_by_hand,
    open_snippet_artifact,
    visible_artifacts,
    with_listed_content,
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

    The view set it is mixed into finds the chat and decides who may read it
    (``get_readable_conversation``) or change it (``get_object``).
    """

    @action(detail=True, methods=["get"], url_path="artifacts")
    def list_artifacts(self, request, conversation_id=None):
        """List the versions of what was made in a chat, newest first."""
        versions = with_listed_content(
            visible_artifacts(self.get_readable_conversation(), request.user)
        )
        return Response(ArtifactSerializer(versions, many=True).data)

    @list_artifacts.mapping.post
    def create_snippet_artifact(self, request, conversation_id=None):
        """Open a message code block as an artifact (idempotent per block)."""
        conversation = self.get_object()
        if conversation.user != request.user:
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

    @action(detail=True, methods=["get"], url_path=r"artifacts/(?P<artifact_id>\d+)")
    def artifact_detail(self, request, conversation_id=None, artifact_id=None):
        """One version of an artifact, always with its content."""
        artifact = get_object_or_404(
            visible_artifacts(self.get_readable_conversation(), request.user),
            id=artifact_id,
        )
        serializer = ArtifactSerializer(artifact, context={"complete": True})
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

        payload = ArtifactContentRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        new_content = payload.validated_data["content"]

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
        new_artifact = edit_by_hand(artifact, new_content.replace("\r\n", "\n"))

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
