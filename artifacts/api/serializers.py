from rest_framework import serializers

from artifacts.models import Artifact


class ArtifactSerializer(serializers.ModelSerializer):
    """
    Clean artifact serializer for DARE tool outputs (charts, diagrams).

    Removed legacy fields: outline, language, estimated_sections, current_section,
    progress, sections_remaining, word_count, latest_checkpoint.
    """

    conversation_id = serializers.CharField(
        source="conversation.conversation_id", read_only=True
    )
    message_id = serializers.PrimaryKeyRelatedField(source="message", read_only=True)

    # Versioning fields
    parent_artifact_id = serializers.PrimaryKeyRelatedField(
        source="parent_artifact",
        read_only=True,
    )
    artifact_group_id = serializers.PrimaryKeyRelatedField(
        source="artifact_group",
        read_only=True,
    )
    version_history = serializers.SerializerMethodField()

    class Meta:
        model = Artifact
        fields = [
            "id",
            "conversation_id",
            "message_id",
            "artifact_type",
            "title",
            "content",
            "filename",
            "content_type",
            "source_tool",
            "status",
            "metadata",
            # Versioning
            "version",
            "parent_artifact_id",
            "artifact_group_id",
            "version_history",
            # Timestamps
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_version_history(self, obj):
        """Get list of versions in this artifact's group."""
        if not obj.artifact_group:
            return []
        versions = obj.artifact_group.versions.filter(is_active=True).order_by(
            "version"
        )
        return [
            {"id": v.id, "version": v.version, "createdAt": v.created_at.isoformat()}
            for v in versions
        ]


class SnippetArtifactRequestSerializer(serializers.Serializer):
    """Open a code block from an assistant message as an editable artifact."""

    message_id = serializers.IntegerField()
    language = serializers.CharField(max_length=40, allow_blank=True)
    content = serializers.CharField(max_length=200_000, trim_whitespace=False)


class ArtifactListSerializer(serializers.ModelSerializer):
    """
    Lightweight artifact serializer for lists (content loaded on demand).

    Used in conversation history and artifact lists.
    """

    conversation_id = serializers.CharField(
        source="conversation.conversation_id", read_only=True
    )

    # Versioning fields
    parent_artifact_id = serializers.PrimaryKeyRelatedField(
        source="parent_artifact",
        read_only=True,
    )
    artifact_group_id = serializers.PrimaryKeyRelatedField(
        source="artifact_group",
        read_only=True,
    )

    class Meta:
        model = Artifact
        fields = [
            "id",
            "conversation_id",
            "artifact_type",
            "title",
            "filename",
            "content_type",
            "source_tool",
            "status",
            # Versioning
            "version",
            "parent_artifact_id",
            "artifact_group_id",
            "created_at",
        ]
        read_only_fields = fields
