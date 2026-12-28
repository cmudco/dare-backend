"""Finds what is worth raising with a user, from their own data only.

Every rule is a plain query: no model reads the user's content and nothing is
billed. Wording and thresholds live in ``assistant.domain.suggestions``.
"""

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain, count
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.utils.translation import gettext as _

from assistant.constants import (
    MAX_ACCOUNT_SUGGESTIONS,
    MAX_SUGGESTIONS,
    PLAN_MAX_ITEMS,
    REPEATED_SETUP_CHATS,
    SUGGESTION_RECENT_DAYS,
    SUGGESTION_REST_DAYS,
    TOUR_PAGES,
    AssistantMessageStatus,
    AssistantRole,
    SuggestionActionType,
    SuggestionAnswer,
    SuggestionLevel,
)
from assistant.domain import suggestions as texts
from assistant.domain.page_context import PageContext, resolve_page_context
from assistant.domain.suggestions import Suggestion
from assistant.models import (
    AssistantMessage,
    AssistantProposal,
    AssistantSuggestionAnswer,
    AssistantThread,
)
from assistant.services.proposal_actions import find_project, live_files
from assistant.services.proposal_service import propose_in_mode
from assistant.services.thread_service import open_thread
from billing.constants import UserWalletPreferenceTypeChoice
from billing.models import UserWalletPreference, Wallet
from conversations.constants import ConversationSource, ErrorCode, SenderType
from conversations.models import Conversation, Message
from conversations.services.interaction_policy import assistant_mode
from conversations.services.source_groups import searchable_instead
from core.services.token_counting import measure_files
from feature_flags.constants import ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.services import resolve_flags_for_user
from files.constants import FileStatus
from files.models import File
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from research.constants import ResearchProjectStatus, StagingItemStatus
from research.models import ResearchProject
from users.constants import InteractionMode, ProactiveHelp
from workflows.constants import WorkflowKind, WorkflowRunStepStatus
from workflows.models import WorkflowRun

# A refused send has its own alert; these are attempts that ran and failed.
_ANSWER_ERRORS = {ErrorCode.AI_RESPONSE_ERROR, ErrorCode.STREAM_ERROR}

# Everything a chat can have picked as a source.
_SOURCE_FIELDS = (
    "selected_file_ids",
    "selected_embedding_ids",
    "selected_folder_ids",
    "selected_read_folder_ids",
    "selected_library_ids",
    "selected_graph_ids",
)


class SuggestionGone(Exception):
    """What the suggestion was about has changed since it was shown."""


@dataclass(frozen=True)
class Scope:
    user: Any
    page: PageContext
    flags: Dict[str, bool]


Rule = Callable[[Scope], Iterable[Optional[Suggestion]]]


def suggestions_for(user, path: str) -> List[Suggestion]:
    """What to raise on this page: one of each kind the user has not answered."""
    if user.proactive_help == ProactiveHelp.OFF:
        return []
    page = resolve_page_context(path)
    answered = set(
        AssistantSuggestionAnswer.active_objects.filter(user=user)
        .filter(
            Q(answer=SuggestionAnswer.MUTED)
            | Q(updated_at__gte=_days_ago(SUGGESTION_REST_DAYS))
        )
        .values_list("kind", "subject")
    )
    found: Dict[str, Suggestion] = {}
    for item in _run(PAGE_RULES.get(page.page.key, (_page_tour,)), user, page):
        if (item.kind, item.subject) in answered or (item.kind, "") in answered:
            continue
        # Opening the page the user is on would do nothing.
        if item.action.target == path.rstrip("/"):
            continue
        found.setdefault(item.kind, item)
    shown = list(found.values())[:MAX_SUGGESTIONS]
    if shown and assistant_mode(user, page.conversation_id) == InteractionMode.MANUAL:
        return [texts.explained_only(item) for item in shown]
    return shown


def account_suggestions(user) -> Dict[str, Any]:
    """The list_suggestions tool: everything that stands out in the account."""
    found = _run(ACCOUNT_RULES, user, resolve_page_context("/"))
    found = found[:MAX_ACCOUNT_SUGGESTIONS]
    return {
        "success": True,
        "suggestions": [
            {
                "title": suggestion.title,
                "detail": suggestion.detail,
                "page": (
                    suggestion.action.target
                    if suggestion.action.type == SuggestionActionType.OPEN
                    else None
                ),
            }
            for suggestion in found
        ],
    }


def record_answer(user, kind: str, subject: str, answer: str) -> None:
    AssistantSuggestionAnswer.objects.update_or_create(
        user=user,
        kind=kind,
        subject="" if answer == SuggestionAnswer.MUTED else subject,
        defaults={"answer": answer},
    )


def muted_kinds(user) -> List[str]:
    return list(
        AssistantSuggestionAnswer.active_objects.filter(
            user=user, answer=SuggestionAnswer.MUTED
        )
        .order_by("created_at")
        .values_list("kind", flat=True)
    )


def unmute(user, kind: str) -> None:
    AssistantSuggestionAnswer.objects.filter(
        user=user, kind=kind, answer=SuggestionAnswer.MUTED
    ).delete()


@transaction.atomic
def prepare_change(user, path: str, kind: str, subject: str) -> AssistantMessage:
    """Write the suggestion's change into the open thread as a card, applied at
    once in Automated mode. The plan is rebuilt here, never taken from the client.
    """
    thread = open_thread(user)
    # Serialises repeated clicks: the second finds the suggestion answered.
    AssistantThread.objects.select_for_update().get(pk=thread.pk)
    suggestion = next(
        (
            item
            for item in suggestions_for(user, path)
            if (item.kind, item.subject) == (kind, subject)
            and item.action.type == SuggestionActionType.PREPARE
        ),
        None,
    )
    if suggestion is None:
        raise SuggestionGone()
    mode = assistant_mode(user, resolve_page_context(path).conversation_id)
    result = propose_in_mode(user, suggestion.action.plan, mode)
    if not result["success"]:
        raise SuggestionGone(result["error"])
    if result.get("applied"):
        content = _("Done: {summary}. You can undo it below.").format(
            summary=suggestion.action.plan["summary"]
        )
    else:
        content = _(
            "{detail}\n\nHere is the change. Nothing happens until you apply it."
        ).format(detail=suggestion.detail)
    message = AssistantMessage.active_objects.create(
        thread=thread,
        role=AssistantRole.ASSISTANT,
        status=AssistantMessageStatus.COMPLETED,
        content=content,
        page_path=path,
    )
    AssistantProposal.active_objects.filter(pk=result["proposal_id"], user=user).update(
        message=message
    )
    record_answer(user, kind, subject, SuggestionAnswer.ACCEPTED)
    return message


def _run(rules: Iterable[Rule], user, page: PageContext) -> List[Suggestion]:
    scope = Scope(user=user, page=page, flags=resolve_flags_for_user(user))
    found = [item for rule in rules for item in rule(scope) if item is not None]
    # Stable: within a level, rules keep their order.
    return sorted(found, key=lambda item: item.level != SuggestionLevel.IMPORTANT)


def _days_ago(days: int) -> datetime:
    return timezone.now() - timedelta(days=days)


def _chats(user):
    return Conversation.active_objects.filter(user=user, source=ConversationSource.DARE)


# --- The open chat -----------------------------------------------------------


def _open_chat(scope: Scope) -> Iterator[Optional[Suggestion]]:
    chat = _chats(scope.user).filter(conversation_id=scope.page.conversation_id).first()
    if chat is None:
        return
    if chat.last_error and chat.last_error["code"] in _ANSWER_ERRORS:
        yield texts.chat_failed(chat.conversation_id, chat.last_error)
    yield from _chat_size(chat)
    if scope.flags.get(ENABLE_RAG):
        yield from _fitting_graphs(chat)


def _chat_title(chat: Conversation) -> str:
    return chat.title or _("Untitled chat")


def _chat_size(chat: Conversation) -> Iterator[Optional[Suggestion]]:
    replies = Message.active_objects.filter(
        conversation=chat,
        sender_type=SenderType.AI_ASSISTANT,
        usage_details__isnull=False,
    )
    readable = searchable_instead(chat)
    if readable.file_ids or readable.folder_ids:
        documents = File.active_objects.filter(user=chat.user, is_media=False).filter(
            Q(id__in=readable.file_ids) | Q(folders__id__in=readable.folder_ids)
        )
        # Without a user, no document is sent to a provider to be counted.
        size = measure_files(documents, chat.selected_model, user=None)
        yield texts.heavy_sources(
            chat.conversation_id,
            _chat_title(chat),
            size.estimated_tokens,
            replies.count(),
        )
        return
    if any(getattr(chat, field) for field in _SOURCE_FIELDS):
        return
    latest = replies.filter(deliberation__isnull=True).order_by("-created_at").first()
    if latest is not None:
        yield texts.long_chat(
            chat.conversation_id,
            # Later rounds of a turn add tool results; the first is the chat.
            latest.usage_details[0]["input_tokens"],
            Message.active_objects.filter(conversation=chat).count(),
        )


def _fitting_graphs(chat: Conversation) -> Iterator[Suggestion]:
    """Finished graphs over every document this chat uses."""
    file_ids = {*chat.selected_file_ids, *chat.selected_embedding_ids}
    if not file_ids or chat.selected_graph_ids:
        return
    graphs = KnowledgeGraph.objects.filter(user=chat.user)
    fitting = (
        graphs.filter(status=GraphStatus.READY, files__in=file_ids)
        .annotate(covered=Count("files", distinct=True))
        .filter(covered=len(file_ids))
    )
    for graph in fitting:
        # A change names its graph, so it needs a name of its own.
        if graphs.filter(name__iexact=graph.name).count() == 1:
            yield texts.graph_fits_chat(
                chat.conversation_id, _chat_title(chat), graph.id, graph.name
            )


# --- Chats and projects --------------------------------------------------------


def _repeated_setup(scope: Scope) -> Iterator[Suggestion]:
    """Sources picked by hand in chat after chat lately, the most repeated first."""
    chats_by_sources: Dict[Tuple[int, ...], List[str]] = defaultdict(list)
    for conversation_id, read, searched in (
        _chats(scope.user)
        .filter(project=None, updated_at__gte=_days_ago(SUGGESTION_RECENT_DAYS))
        .values_list("conversation_id", "selected_file_ids", "selected_embedding_ids")
    ):
        sources = tuple(sorted({*read, *searched}))
        if 0 < len(sources) <= PLAN_MAX_ITEMS:
            chats_by_sources[sources].append(conversation_id)
    repeated = [
        (sources, chats[:PLAN_MAX_ITEMS])
        for sources, chats in chats_by_sources.items()
        if len(chats) >= REPEATED_SETUP_CHATS
    ]
    for sources, chats in sorted(repeated, key=lambda item: -len(item[1])):
        files = list(
            live_files(scope.user, sources).order_by("id").values_list("id", "name")
        )
        if not files:
            continue
        yield texts.repeated_setup(
            hashlib.sha256(repr(sources).encode()).hexdigest()[:16],
            chats,
            [file_id for file_id, _name in files],
            _free_project_name(scope.user, texts.project_name(files[0][1] or "")),
        )


def _free_project_name(user, name: str) -> str:
    """The name, numbered if a project has it: the change must not join that one."""
    names = chain([name], (f"{name} {number}" for number in count(2)))
    return next(free for free in names if find_project(user, free) is None)


def _chats_unsorted(scope: Scope) -> Iterator[Optional[Suggestion]]:
    yield texts.chats_unsorted(_chats(scope.user).filter(project=None).count())


# --- Files ---------------------------------------------------------------------


def _files_failed(scope: Scope) -> Iterator[Optional[Suggestion]]:
    failed = File.active_objects.filter(
        user=scope.user,
        is_media=False,
        status=FileStatus.FAILED,
        updated_at__gte=_days_ago(SUGGESTION_RECENT_DAYS),
    ).aggregate(count=Count("id"), latest=Max("updated_at"))
    yield texts.files_failed(failed["count"], failed["latest"])


def _files_unsorted(scope: Scope) -> Iterator[Optional[Suggestion]]:
    yield texts.files_unsorted(
        File.active_objects.filter(
            user=scope.user, is_media=False, folders=None, tags=None
        ).count()
    )


# --- Knowledge graphs, research and workflows ------------------------------------


def _graphs(scope: Scope) -> Iterator[Optional[Suggestion]]:
    if not scope.flags.get(ENABLE_RAG):
        return
    for graph in KnowledgeGraph.objects.filter(
        user=scope.user,
        status__in=(
            GraphStatus.FAILED,
            GraphStatus.AWAITING_APPROVAL,
            GraphStatus.READY,
        ),
    ).prefetch_related("unread_files"):
        if graph.status == GraphStatus.FAILED:
            yield texts.graph_failed(graph.id, graph.job_id, graph.name)
        elif graph.status == GraphStatus.AWAITING_APPROVAL:
            yield texts.graph_awaits_approval(graph.id, graph.job_id, graph.name)
        else:
            unread = [file.id for file in graph.unread_files.all()]
            if unread:
                yield texts.graph_outdated(graph.id, graph.name, unread)


def _research_to_review(scope: Scope) -> Iterator[Suggestion]:
    if not scope.flags.get(ENABLE_RESEARCH):
        return
    waiting = Q(
        staging_items__status=StagingItemStatus.STAGED,
        staging_items__is_active=True,
        staging_items__is_deleted=False,
    )
    for project in (
        ResearchProject.active_objects.filter(user=scope.user)
        .exclude(status=ResearchProjectStatus.ARCHIVED)
        .annotate(
            waiting=Count("staging_items", filter=waiting),
            newest=Max("staging_items__id", filter=waiting),
        )
        .filter(waiting__gt=0)
        .order_by("-newest")
    ):
        yield texts.research_to_review(
            project.id, project.title, project.waiting, project.newest
        )


def _workflows_failed(scope: Scope) -> Iterator[Suggestion]:
    """Workflows whose latest run failed; a later good run settles them."""
    latest = (
        WorkflowRun.active_objects.filter(
            user=scope.user,
            workflow__kind=WorkflowKind.USER,
            workflow__is_deleted=False,
            created_at__gte=_days_ago(SUGGESTION_RECENT_DAYS),
        )
        .order_by("workflow_id", "-created_at")
        .distinct("workflow_id")
        .select_related("workflow")
    )
    failed = [run for run in latest if run.status == WorkflowRunStepStatus.FAILED]
    for run in sorted(failed, key=lambda item: item.created_at, reverse=True):
        yield texts.workflow_failed(run.id, run.workflow.title)


# --- Account ---------------------------------------------------------------------


def _wallet_low(scope: Scope) -> Iterator[Optional[Suggestion]]:
    preference = UserWalletPreference.objects.filter(user=scope.user).first()
    if (
        preference
        and preference.active_wallet_type != UserWalletPreferenceTypeChoice.DARE
    ):
        return
    wallet = Wallet.objects.filter(user=scope.user).first()
    if wallet is not None:
        yield texts.wallet_low(wallet.balance, timezone.localdate())


def _page_tour(scope: Scope) -> Iterator[Optional[Suggestion]]:
    page = scope.page.page
    # The chat page starts its own tour on a first visit.
    if page.key in TOUR_PAGES and page.key != "conversation":
        yield texts.page_tour(page.key, page.title, _chats(scope.user).count())


ACCOUNT_RULES: Tuple[Rule, ...] = (
    _files_failed,
    _graphs,
    _workflows_failed,
    _wallet_low,
    _research_to_review,
    _repeated_setup,
    _files_unsorted,
    _chats_unsorted,
)

# What each page raises; any other page only offers its tour.
PAGE_RULES: Dict[str, Tuple[Rule, ...]] = {
    "conversation": (_open_chat, _wallet_low),
    "dashboard": (
        _files_failed,
        _graphs,
        _workflows_failed,
        _wallet_low,
        _research_to_review,
        _repeated_setup,
        _page_tour,
    ),
    "projects": (_repeated_setup, _chats_unsorted, _page_tour),
    "files": (_files_failed, _files_unsorted, _page_tour),
    "knowledge_graphs": (_graphs, _page_tour),
    "workflows": (_workflows_failed, _page_tour),
    "research": (_research_to_review, _page_tour),
    "billing": (_wallet_low, _page_tour),
}
