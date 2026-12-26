from django.urls import path

from assistant.api.views import (
    AnswerSuggestionView,
    ApplyProposalView,
    AssistantNewsThreadView,
    AssistantNewThreadView,
    AssistantOpenThreadView,
    AssistantThreadHistoryView,
    AssistantThreadView,
    DiscardProposalView,
    MutedSuggestionsView,
    PrepareSuggestionView,
    RestoreProposalView,
    SuggestionsView,
    UndoProposalView,
    UnmuteSuggestionView,
)

urlpatterns = [
    path("assistant/thread/", AssistantThreadView.as_view(), name="thread"),
    path("assistant/thread/new/", AssistantNewThreadView.as_view(), name="new-thread"),
    path("assistant/threads/", AssistantThreadHistoryView.as_view(), name="threads"),
    path(
        "assistant/threads/<int:thread_id>/open/",
        AssistantOpenThreadView.as_view(),
        name="open-thread",
    ),
    path(
        "assistant/threads/news/<int:notification_id>/",
        AssistantNewsThreadView.as_view(),
        name="open-news-thread",
    ),
    path(
        "assistant/proposals/<int:proposal_id>/apply/",
        ApplyProposalView.as_view(),
        name="apply-proposal",
    ),
    path(
        "assistant/proposals/<int:proposal_id>/undo/",
        UndoProposalView.as_view(),
        name="undo-proposal",
    ),
    path(
        "assistant/proposals/<int:proposal_id>/discard/",
        DiscardProposalView.as_view(),
        name="discard-proposal",
    ),
    path(
        "assistant/proposals/<int:proposal_id>/restore/",
        RestoreProposalView.as_view(),
        name="restore-proposal",
    ),
    path("assistant/suggestions/", SuggestionsView.as_view(), name="suggestions"),
    path(
        "assistant/suggestions/answer/",
        AnswerSuggestionView.as_view(),
        name="answer-suggestion",
    ),
    path(
        "assistant/suggestions/prepare/",
        PrepareSuggestionView.as_view(),
        name="prepare-suggestion",
    ),
    path(
        "assistant/suggestions/muted/",
        MutedSuggestionsView.as_view(),
        name="muted-suggestions",
    ),
    path(
        "assistant/suggestions/muted/<str:kind>/",
        UnmuteSuggestionView.as_view(),
        name="unmute-suggestion",
    ),
]
