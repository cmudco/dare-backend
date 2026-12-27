from rest_framework import serializers

from artifacts.domain.kinds import KINDS
from artifacts.models import Artifact


class ArtifactSerializer(serializers.ModelSerializer):
    """One version of an artifact, the same in REST, socket events, chat history and
    workflow results.

    ``content`` is null for a PDF, which is large, and for the older versions in a chat.
    The detail view of a chat has it: ``context={"complete": True}``. Workflows have no
    such view, so their older versions keep it, and a PDF comes from
    ``/api/artifacts/<id>/download/``.
    """

    conversation_id = serializers.CharField(
        source="conversation.conversation_id", read_only=True, allow_null=True
    )
    content = serializers.SerializerMethodField()

    class Meta:
        model = Artifact
        fields = [
            "id",
            "group_id",
            "kind",
            "title",
            "version",
            "created_at",
            "content",
            "language",
            "message_id",
            "position",
            "conversation_id",
        ]
        read_only_fields = fields

    def get_content(self, artifact: Artifact) -> str | None:
        if self.context.get("complete"):
            return artifact.content
        older_in_chat = artifact.conversation_id and not artifact.is_newest
        sent_along = KINDS[artifact.kind].in_lists and not older_in_chat
        return artifact.content if sent_along else None


class SnippetArtifactRequestSerializer(serializers.Serializer):
    """Open a code block from an assistant message as an editable artifact."""

    message_id = serializers.IntegerField()
    language = serializers.CharField(max_length=40, allow_blank=True)
    content = serializers.CharField(max_length=200_000, trim_whitespace=False)
