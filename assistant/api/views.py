from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.api.serializers import (
    AssistantMessageSerializer,
    AssistantProposalSerializer,
    AssistantThreadSerializer,
    AssistantThreadSummarySerializer,
    MutedSuggestionSerializer,
    PagePathSerializer,
    PrepareSuggestionSerializer,
    ProposalActionIdsSerializer,
    SuggestionAnswerSerializer,
    SuggestionSerializer,
)
from assistant.constants import SuggestionKind
from assistant.services.proposal_service import (
    ProposalConflict,
    ProposalNotFound,
    apply_actions,
    discard_proposal,
    restore_proposal,
    undo_actions,
)
from assistant.services.suggestion_service import (
    SuggestionGone,
    muted_kinds,
    prepare_change,
    record_answer,
    suggestions_for,
    unmute,
)
from assistant.services.thread_service import (
    AssistantThreadNotFound,
    open_news_thread,
    open_thread,
    recent_messages,
    reopen_thread,
    start_new_thread,
    thread_history,
    usage,
)


def _thread_payload(thread, user) -> dict:
    return AssistantThreadSerializer(
        {
            "id": thread.id,
            "notification_id": thread.notification_id,
            "messages": recent_messages(thread),
            "usage": usage(user),
        }
    ).data


class AssistantThreadView(APIView):
    """The user's open assistant thread with its recent messages."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_thread_payload(open_thread(request.user), request.user))


class AssistantNewThreadView(APIView):
    """Close the open thread and start an empty one ("New chat")."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        thread = start_new_thread(request.user)
        return Response(
            _thread_payload(thread, request.user), status=status.HTTP_201_CREATED
        )


class AssistantThreadHistoryView(APIView):
    """The user's past conversations with the assistant, newest first."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            AssistantThreadSummarySerializer(
                thread_history(request.user), many=True
            ).data
        )


class AssistantOpenThreadView(APIView):
    """Switch to a past conversation; it becomes the open thread."""

    permission_classes = [IsAuthenticated]

    def post(self, request, thread_id: int):
        try:
            thread = reopen_thread(request.user, thread_id)
        except AssistantThreadNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_thread_payload(thread, request.user))


class AssistantNewsThreadView(APIView):
    """Switch to the conversation about one notification, new on the first visit."""

    permission_classes = [IsAuthenticated]

    def post(self, request, notification_id: int):
        try:
            thread = open_news_thread(request.user, notification_id)
        except AssistantThreadNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_thread_payload(thread, request.user))


class ProposalView(APIView):
    """Move one of the user's proposals between applied, pending and discarded."""

    permission_classes = [IsAuthenticated]
    takes_action_ids = False

    def change(self, user, proposal_id: int, body: dict):
        raise NotImplementedError

    def post(self, request, proposal_id: int):
        body = {}
        if self.takes_action_ids:
            serializer = ProposalActionIdsSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            body = serializer.validated_data
        try:
            proposal = self.change(request.user, proposal_id, body)
        except ProposalNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        except ProposalConflict as conflict:
            return Response({"error": str(conflict)}, status=status.HTTP_409_CONFLICT)
        return Response(AssistantProposalSerializer(proposal).data)


class ApplyProposalView(ProposalView):
    takes_action_ids = True

    def change(self, user, proposal_id, body):
        return apply_actions(
            user,
            proposal_id,
            body.get("action_ids"),
            model_choices=body.get("model_choices"),
        )


class UndoProposalView(ProposalView):
    takes_action_ids = True

    def change(self, user, proposal_id, body):
        return undo_actions(user, proposal_id, body.get("action_ids"))


class DiscardProposalView(ProposalView):
    def change(self, user, proposal_id, body):
        return discard_proposal(user, proposal_id)


class RestoreProposalView(ProposalView):
    def change(self, user, proposal_id, body):
        return restore_proposal(user, proposal_id)


class SuggestionsView(APIView):
    """What Ask DARE noticed that fits the page the user is on."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        page = PagePathSerializer(data=request.query_params)
        page.is_valid(raise_exception=True)
        found = suggestions_for(request.user, page.validated_data["path"])
        return Response(SuggestionSerializer(found, many=True).data)


class AnswerSuggestionView(APIView):
    """Record that a suggestion was accepted, dismissed or its kind turned off."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = SuggestionAnswerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        record_answer(request.user, **serializer.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PrepareSuggestionView(APIView):
    """Turn a suggestion into a change card in the open thread."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PrepareSuggestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            message = prepare_change(request.user, **serializer.validated_data)
        except SuggestionGone:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(
            AssistantMessageSerializer(message).data, status=status.HTTP_201_CREATED
        )


class MutedSuggestionsView(APIView):
    """The kinds of suggestion the user turned off."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        muted = [
            {"kind": kind, "label": SuggestionKind(kind).label}
            for kind in muted_kinds(request.user)
        ]
        return Response(MutedSuggestionSerializer(muted, many=True).data)


class UnmuteSuggestionView(APIView):
    """Turn a kind of suggestion back on."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, kind: str):
        unmute(request.user, kind)
        return Response(status=status.HTTP_204_NO_CONTENT)
