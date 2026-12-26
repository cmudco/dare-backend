from rest_framework import serializers


class SkillSerializer(serializers.Serializer):
    name = serializers.CharField()
    label = serializers.CharField()
    icon = serializers.CharField()
    hint = serializers.CharField()
