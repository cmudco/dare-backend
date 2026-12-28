"""Serializer fields shared by the apps."""

from rest_framework import serializers


class OwnRelatedField(serializers.PrimaryKeyRelatedField):
    """Accepts only what belongs to the user who asks."""

    def get_queryset(self):
        return super().get_queryset().filter(user=self.context["request"].user)
