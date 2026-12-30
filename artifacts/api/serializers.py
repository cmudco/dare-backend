from rest_framework import serializers

from artifacts.models import Artifact


class ArtifactSerializer(serializers.ModelSerializer):
    """One version of an artifact, the same in REST, socket events and workflow
    results.

    ``content`` is null unless the version ``is_sent_whole``. The detail view of a chat
    has it: ``context={"complete": True}``. A workflow has no such view: its PDFs come
    from ``/api/artifacts/<id>/download/``.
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
            "is_draft",
            "position",
            "conversation_id",
        ]
        read_only_fields = fields

    def get_content(self, artifact: Artifact) -> str | None:
        is_whole = self.context.get("complete") or artifact.is_sent_whole
        return artifact.content if is_whole else None


class ArtifactContentRequestSerializer(serializers.Serializer):
    """The source as its owner corrected it by hand."""

    content = serializers.CharField(max_length=200_000, trim_whitespace=False)

    def validate_content(self, content: str) -> str:
        """A browser may send Windows line endings, which no edit by a model would match."""
        return content.replace("\r\n", "\n")


class SnippetArtifactRequestSerializer(ArtifactContentRequestSerializer):
    """Open a code block from an assistant message as an editable artifact."""

    message_id = serializers.IntegerField()
    language = serializers.CharField(max_length=40, allow_blank=True)
