import base64
import logging

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from artifacts.api.serializers import (
    ArtifactContentRequestSerializer,
    ArtifactSerializer,
    SnippetArtifactRequestSerializer,
)
from artifacts.constants import ArtifactKind
from artifacts.domain.file_names import pdf_file_name
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    edit_by_hand,
    open_snippet_artifact,
    visible_artifacts,
    with_listed_content,
)
from assessments.services.lock import scope_to_running_assessment
from conversations.models import Message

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

        # A PDF is a finished file: it has no source to correct.
        with_source = Artifact.active_objects.exclude(kind=ArtifactKind.PDF)
        artifact = get_object_or_404(
            _artifacts_within_assessment(with_source, request.user),
            id=artifact_id,
        )

        # Verify user owns this artifact's host (conversation or workflow)
        if artifact.owner != request.user:
            return Response(
                {"error": "You do not have permission to modify this artifact"},
                status=status.HTTP_403_FORBIDDEN,
            )

        new_artifact = edit_by_hand(artifact, new_content)

        logger.info(
            f"Artifact {artifact_id} content updated via manual edit, "
            f"created new version {new_artifact.id} (v{new_artifact.version})"
        )

        # Return the new artifact using the serializer
        serializer = ArtifactSerializer(new_artifact)
        return Response(serializer.data, status=status.HTTP_200_OK)


class ArtifactDownloadView(APIView):
    """The file of a PDF. The browser makes every other file itself."""

    permission_classes = [IsAuthenticated]

    def get(self, request, artifact_id):
        pdfs = Artifact.active_objects.filter(kind=ArtifactKind.PDF)
        artifact = get_object_or_404(
            _artifacts_within_assessment(pdfs, request.user), id=artifact_id
        )
        if artifact.owner != request.user:
            return Response(
                {"error": "You do not have permission to download this artifact"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # The finished file is kept as a data: address.
        _, encoded = artifact.content.split(";base64,")
        name = pdf_file_name(artifact.title)
        return HttpResponse(
            base64.b64decode(encoded),
            content_type="application/pdf",
            headers={"Content-Disposition": content_disposition_header(True, name)},
        )
