from rest_framework import serializers

from assessments.constants import AssessmentFeature
from assessments.models import Assessment
from prompts.models import Prompt
from users.models import AccessCodeGroup


class StudentAssessmentSerializer(serializers.ModelSerializer):
    """An assessment as its student sees it. The master prompt is never included."""

    instructor = serializers.SerializerMethodField()

    class Meta:
        model = Assessment
        fields = [
            "id",
            "title",
            "starts_at",
            "ends_at",
            "student_note",
            "allowed_features",
            "instructor",
        ]

    def get_instructor(self, assessment: Assessment) -> str:
        owner = assessment.group.group_owner
        return owner.get_full_name() if owner else ""


class JoinAssessmentSerializer(serializers.Serializer):
    access_code = serializers.CharField(max_length=255, trim_whitespace=True)


class OwnSavedPromptField(serializers.PrimaryKeyRelatedField):
    """One of the requesting instructor's own saved prompts."""

    def get_queryset(self):
        return Prompt.active_objects.filter(user=self.context["request"].user)


class AssessmentSettingsSerializer(serializers.ModelSerializer):
    """What an instructor sets for their group's assessment.

    The master prompt is either written or picked. A picked saved prompt is
    copied into ``master_prompt`` when the settings are saved, so the text an
    assessment runs under never changes behind the instructor's back.
    """

    allowed_features = serializers.ListField(
        child=serializers.ChoiceField(choices=AssessmentFeature.choices)
    )
    saved_prompt = OwnSavedPromptField(allow_null=True)
    saved_prompt_title = serializers.CharField(
        source="saved_prompt.title", read_only=True, default=None
    )

    class Meta:
        model = Assessment
        fields = [
            "is_active",
            "title",
            "starts_at",
            "ends_at",
            "master_prompt",
            "saved_prompt",
            "saved_prompt_title",
            "student_note",
            "allowed_features",
        ]
        extra_kwargs = {
            "is_active": {"required": True},
            "master_prompt": {"required": True},
            "student_note": {"required": True},
        }

    def validate_allowed_features(self, features):
        return sorted(set(features))

    def validate(self, attrs):
        if attrs["ends_at"] <= attrs["starts_at"]:
            raise serializers.ValidationError(
                {"ends_at": "The end must be after the start."}
            )
        if attrs["saved_prompt"]:
            attrs["master_prompt"] = attrs["saved_prompt"].content
        return attrs


class OwnedGroupSerializer(serializers.ModelSerializer):
    """An owned access code group with its assessment settings, if it has any."""

    assessment = serializers.SerializerMethodField()

    class Meta:
        model = AccessCodeGroup
        fields = ["id", "access_code", "notes", "assessment"]

    def get_assessment(self, group: AccessCodeGroup):
        assessment = getattr(group, "assessment", None)
        return AssessmentSettingsSerializer(assessment).data if assessment else None


class ParticipantSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    name = serializers.CharField(source="get_full_name")
    conversation_count = serializers.IntegerField()
    message_count = serializers.IntegerField()
    last_message_at = serializers.DateTimeField()


class TranscriptRowSerializer(serializers.Serializer):
    student_email = serializers.EmailField()
    conversation_id = serializers.CharField()
    conversation_title = serializers.CharField()
    sent_at = serializers.DateTimeField()
    role = serializers.CharField()
    model = serializers.CharField()
    text = serializers.CharField()
    made = serializers.CharField(allow_blank=True)
    original_text = serializers.CharField(allow_blank=True)
    is_edited = serializers.BooleanField()
    is_regenerated = serializers.BooleanField()
    is_deleted = serializers.BooleanField()


class TranscriptQuerySerializer(serializers.Serializer):
    student = serializers.IntegerField(required=False)
