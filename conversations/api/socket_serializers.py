"""Payload contracts for `/chat` socket events."""

from rest_framework import serializers

from conversations.constants import ToolApprovalDecision


class ToolApprovalSerializer(serializers.Serializer):
    conversationId = serializers.CharField()
    messageId = serializers.IntegerField()
    toolCallId = serializers.CharField()
    decision = serializers.ChoiceField(choices=ToolApprovalDecision.choices)
