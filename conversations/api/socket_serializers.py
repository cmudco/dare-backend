"""Payload contracts for `/chat` socket events."""

from rest_framework import serializers

from conversations.constants import ToolApprovalDecision


class ToolCallAnswerSerializer(serializers.Serializer):
    toolCallId = serializers.CharField()
    decision = serializers.ChoiceField(choices=ToolApprovalDecision.choices)
    arguments = serializers.DictField(required=False)


class ToolApprovalSerializer(serializers.Serializer):
    conversationId = serializers.CharField()
    messageId = serializers.IntegerField()
    answers = ToolCallAnswerSerializer(many=True, allow_empty=False)


class ArtifactReportSerializer(serializers.Serializer):
    conversationId = serializers.CharField()
    artifactId = serializers.IntegerField()
    # Null: it ran.
    error = serializers.CharField(allow_null=True, allow_blank=True)
