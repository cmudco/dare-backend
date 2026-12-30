from rest_framework import serializers

from assistant.constants import (
    MESSAGE_MAX_LENGTH,
    PAGE_PATH_MAX_LENGTH,
    PLAN_MAX_ACTIONS,
    SUGGESTION_SUBJECT_MAX_LENGTH,
    ProposalActionStatus,
    ProposalActionType,
    SuggestionActionType,
    SuggestionAnswer,
    SuggestionKind,
    SuggestionLevel,
)
from assistant.models import AssistantMessage, AssistantProposal
from mcp.domain.ask_dare import Effect


class ProposalFileSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()


class ProposalConversationSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()


class ProposalModelOptionSerializer(serializers.Serializer):
    model_ref = serializers.CharField()
    model_name = serializers.CharField()
    role = serializers.CharField(allow_null=True)
    why = serializers.CharField()
    input_usd_per_million_tokens = serializers.CharField(allow_null=True)
    output_usd_per_million_tokens = serializers.CharField(allow_null=True)


class ProposalPromptSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    title = serializers.CharField()
    why = serializers.CharField()


class ProposalAgentSerializer(serializers.Serializer):
    """The models a create_agent action offers; the user picks one on apply."""

    prompt = ProposalPromptSerializer(allow_null=True)
    options = ProposalModelOptionSerializer(many=True)
    enable_web_search = serializers.BooleanField()
    web_search_why = serializers.CharField(allow_blank=True)
    # Cards from before agents could have other tools hold none.
    tools = serializers.ListField(child=serializers.CharField(), default=list)
    selected_model_ref = serializers.CharField(allow_null=True)


class RunDetailSerializer(serializers.Serializer):
    label = serializers.CharField()
    value = serializers.CharField()


class ProposalRunSerializer(serializers.Serializer):
    """An action of the DARE MCP; its raw inputs and answer stay private."""

    area = serializers.CharField()
    effect = serializers.ChoiceField(choices=[effect.value for effect in Effect])
    button = serializers.CharField()
    details = RunDetailSerializer(many=True)
    price_usd = serializers.FloatField(allow_null=True)
    seen_by_others = serializers.BooleanField()
    # Waits in the message box of the chat the action opens.
    question = serializers.CharField(allow_blank=True)
    goes_there = serializers.BooleanField()
    # Where to see the result; empty until it ran.
    page = serializers.CharField(allow_blank=True)


class ProposalActionSerializer(serializers.Serializer):
    """One proposed change as the user sees it; the undo journal stays private."""

    id = serializers.CharField()
    type = serializers.ChoiceField(choices=ProposalActionType.choices)
    name = serializers.CharField(allow_blank=True)
    is_new = serializers.BooleanField()
    description = serializers.CharField(allow_blank=True)
    files = ProposalFileSerializer(many=True)
    conversations = ProposalConversationSerializer(many=True)
    # Plans recorded before these were added lack them.
    agent = ProposalAgentSerializer(allow_null=True, default=None)
    run = ProposalRunSerializer(allow_null=True, default=None)
    can_undo = serializers.BooleanField(default=True)
    # What it leads to that its name does not say.
    notice = serializers.CharField(allow_blank=True, default="")
    status = serializers.ChoiceField(choices=ProposalActionStatus.choices)
    notes = serializers.ListField(child=serializers.CharField())


class AssistantProposalSerializer(serializers.ModelSerializer):
    actions = ProposalActionSerializer(many=True, source="plan.actions")

    class Meta:
        model = AssistantProposal
        fields = ("id", "status", "summary", "actions")
        read_only_fields = fields


class ProposalActionIdsSerializer(serializers.Serializer):
    """Which actions to apply or undo; omitted means all of them."""

    action_ids = serializers.ListField(
        child=serializers.CharField(max_length=8),
        max_length=PLAN_MAX_ACTIONS,
        required=False,
    )
    model_choices = serializers.DictField(
        child=serializers.CharField(max_length=512),
        required=False,
        help_text="Apply only: create_agent action id -> the offered model picked.",
    )
    price_usd = serializers.FloatField(
        required=False,
        allow_null=True,
        help_text="Apply only: the price the card showed.",
    )


class QuotedNewsSerializer(serializers.Serializer):
    """The news a question is about."""

    id = serializers.IntegerField()
    title = serializers.CharField()


class AssistantMessageSerializer(serializers.ModelSerializer):
    news = QuotedNewsSerializer(source="notification", allow_null=True, read_only=True)
    proposals = AssistantProposalSerializer(many=True, read_only=True)

    class Meta:
        model = AssistantMessage
        fields = (
            "id",
            "thread_id",
            "news",
            "page_path",
            "role",
            "content",
            "status",
            "tool_calls",
            "proposals",
            "created_at",
        )
        read_only_fields = fields


class AssistantUsageSerializer(serializers.Serializer):
    used_today = serializers.IntegerField()
    daily_limit = serializers.IntegerField()


class AssistantThreadSummarySerializer(serializers.Serializer):
    """A chat the user started, or a project channel they have used."""

    id = serializers.IntegerField()
    project_id = serializers.IntegerField(allow_null=True)
    title = serializers.CharField(allow_null=True)
    last_message_at = serializers.DateTimeField()


class AssistantThreadSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    messages = AssistantMessageSerializer(many=True)
    usage = AssistantUsageSerializer()


class PagePathSerializer(serializers.Serializer):
    """The route the user is on."""

    path = serializers.RegexField(
        r"^/[\w\-/]*$", max_length=PAGE_PATH_MAX_LENGTH, default="/"
    )


class AssistantSendSerializer(PagePathSerializer):
    """Socket ``send_message`` payload."""

    thread_id = serializers.IntegerField()
    message = serializers.CharField(max_length=MESSAGE_MAX_LENGTH, trim_whitespace=True)
    notification_id = serializers.IntegerField(allow_null=True, default=None)


class SuggestionActionSerializer(serializers.Serializer):
    """The one step a suggestion offers; a prepared plan stays on the server."""

    type = serializers.ChoiceField(choices=SuggestionActionType.choices)
    label = serializers.CharField()
    target = serializers.CharField(allow_blank=True)


class SuggestionSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=SuggestionKind.choices)
    subject = serializers.CharField()
    level = serializers.ChoiceField(choices=SuggestionLevel.choices)
    title = serializers.CharField()
    detail = serializers.CharField()
    action = SuggestionActionSerializer()


class SuggestionKeySerializer(serializers.Serializer):
    """Names one shown suggestion."""

    kind = serializers.ChoiceField(choices=SuggestionKind.choices)
    subject = serializers.CharField(max_length=SUGGESTION_SUBJECT_MAX_LENGTH)


class SuggestionAnswerSerializer(SuggestionKeySerializer):
    answer = serializers.ChoiceField(choices=SuggestionAnswer.choices)


class PrepareSuggestionSerializer(SuggestionKeySerializer, PagePathSerializer):
    pass


class MutedSuggestionSerializer(serializers.Serializer):
    """A kind of suggestion the user turned off."""

    kind = serializers.ChoiceField(choices=SuggestionKind.choices)
    label = serializers.CharField()
