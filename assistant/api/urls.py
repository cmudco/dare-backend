from django.urls import path

from assistant.api.views import (
    AnswerSuggestionView,
    ApplyProposalView,
    AssistantChatsView,
    AssistantThreadView,
    DiscardProposalView,
    MutedSuggestionsView,
    PrepareSuggestionView,
    ProjectThreadView,
    RestoreProposalView,
    SuggestionsView,
    TodayThreadView,
    UndoProposalView,
    UnmuteSuggestionView,
)

urlpatterns = [
    path("assistant/today/", TodayThreadView.as_view(), name="today"),
    path("assistant/chats/", AssistantChatsView.as_view(), name="chats"),
    path(
        "assistant/threads/<int:thread_id>/",
        AssistantThreadView.as_view(),
        name="thread",
    ),
    path(
        "assistant/projects/<int:project_id>/",
        ProjectThreadView.as_view(),
        name="project-thread",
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
