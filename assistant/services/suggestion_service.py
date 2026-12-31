"""Finds what is worth raising with a user, from their own data only.

Every rule is a plain query: no model reads the user's content and nothing is
billed. Wording and thresholds live in ``assistant.domain.suggestions``.
"""

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain, count
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from django.db import transaction
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.functions import MD5, Length
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from agents.models import Agent
from assistant.constants import (
    MAX_ACCOUNT_SUGGESTIONS,
    MAX_SUGGESTIONS,
    PLAN_MAX_ITEMS,
    REPEATED_QUESTION_LENGTHS,
    REPEATED_SETUP_CHATS,
    SORTING_REST_DAYS,
    SUGGESTION_HABIT_DAYS,
    SUGGESTION_RECENT_DAYS,
    SUGGESTION_REST_DAYS,
    TOUR_PAGES,
    AgentTool,
    AssistantMessageStatus,
    AssistantRole,
    SuggestionActionType,
    SuggestionAnswer,
    SuggestionKind,
    SuggestionLevel,
)
from assistant.domain import suggestions as texts
from assistant.domain.change_plan import PROJECT
from assistant.domain.page_context import PageContext, resolve_page_context
from assistant.domain.suggestions import Suggestion
from assistant.models import (
    AssistantMessage,
    AssistantProposal,
    AssistantSuggestionAnswer,
    AssistantThread,
)
from assistant.services.proposal_actions import live_files, named
from assistant.services.proposal_service import propose_changes
from assistant.services.thread_service import today_thread
from billing.constants import UserWalletPreferenceTypeChoice
from billing.models import UserWalletPreference, Wallet
from conversations.constants import ConversationSource, SenderType
from conversations.models import Conversation, Message
from conversations.services.source_groups import searchable_instead
from core.services.token_counting import measure_files
from feature_flags.constants import ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.services import resolve_flags_for_user
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from notifications.services import waiting_for
from projects.models import PersonalProject
from prompts.models import Prompt
from research.constants import ResearchProjectStatus, StagingItemStatus
from research.models import ResearchProject
from users.constants import ProactiveHelp
from workflows.constants import WorkflowKind, WorkflowRunStepStatus
from workflows.models import Workflow, WorkflowRun

# Everything a chat can have picked as a source.
_SOURCE_FIELDS = (
    "selected_file_ids",
    "selected_embedding_ids",
    "selected_folder_ids",
    "selected_read_folder_ids",
    "selected_library_ids",
    "selected_graph_ids",
)
# The switches of a chat that an agent keeps, by what the app calls them.
_TOOL_SWITCHES = {
    "web_search_enabled": gettext_lazy("web search"),
    **dict(AgentTool.choices),
}
# An agent calls this one differently.
_AGENT_FIELDS = {"web_search_enabled": "enable_web_search"}
_SORTING = (SuggestionKind.FILES_UNSORTED, SuggestionKind.CHATS_UNSORTED)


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
    answered = _answered(user)
    found: Dict[str, Suggestion] = {}
    for item in _run(PAGE_RULES.get(page.page.key, (_page_tour,)), user, page):
        if (item.kind, item.subject) in answered or (item.kind, "") in answered:
            continue
        # Opening the page the user is on would do nothing.
        if item.action.target == path.rstrip("/"):
            continue
        found.setdefault(item.kind, item)
    return list(found.values())[:MAX_SUGGESTIONS]


def _answered(user) -> Set[Tuple[str, str]]:
    """What the user has answered and does not want to hear again yet."""
    sorted_since = Q(kind__in=_SORTING, answer=SuggestionAnswer.ACCEPTED) & Q(
        updated_at__lt=_days_ago(SORTING_REST_DAYS)
    )
    return set(
        AssistantSuggestionAnswer.active_objects.filter(user=user)
        .filter(
            Q(answer=SuggestionAnswer.MUTED)
            # A tour taken or refused is not offered twice.
            | Q(kind=SuggestionKind.PAGE_TOUR)
            | Q(updated_at__gte=_days_ago(SUGGESTION_REST_DAYS))
        )
        .exclude(sorted_since)
        .values_list("kind", "subject")
    )


def account_suggestions(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The list_suggestions tool: what waits for the user, then what any page would
    raise, wherever they are. Who asks also hears what they put off or turned off."""
    chat = arguments.get("conversation_id")
    page = resolve_page_context(f"/conversation/{chat}" if chat else "/")
    rules = dict.fromkeys((*ACCOUNT_RULES, *chain(*PAGE_RULES.values())))
    found = _run(rules, user, page)
    # One of each kind comes first, so that many of one cannot push out another.
    first: Dict[str, Suggestion] = {}
    for item in found:
        first.setdefault(item.kind, item)
    ordered = [*first.values(), *(i for i in found if i not in first.values())]
    return {
        "success": True,
        "waiting_for_the_user": [
            {"title": news.title, "detail": news.message, "page": news.action_url}
            for news in waiting_for(user)[:MAX_ACCOUNT_SUGGESTIONS]
        ],
        "suggestions": [_told(item) for item in ordered[:MAX_ACCOUNT_SUGGESTIONS]],
    }


def _told(suggestion: Suggestion) -> Dict[str, Any]:
    action = suggestion.action
    opens = action.type == SuggestionActionType.OPEN
    return {
        "title": suggestion.title,
        "detail": suggestion.detail,
        "page": action.target if opens else None,
        "request": None if opens else action.target or action.plan["summary"],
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
    """Write the suggestion's change into Today as a card. The plan is rebuilt
    here, never taken from the client."""
    thread = today_thread(user)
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
    result = propose_changes(user, suggestion.action.plan)
    if not result["success"]:
        raise SuggestionGone(result["error"])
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
    if not Message.active_objects.filter(conversation=chat).exists():
        yield from _files_unused(scope)
    yield from _chat_size(chat)
    if scope.flags.get(ENABLE_RAG):
        yield from _fitting_graphs(chat)
        yield from _fitting_projects(chat)
    yield from _question_of(chat)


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


def _fitting_projects(chat: Conversation) -> Iterator[Suggestion]:
    """Projects that hold everything a chat without one has picked."""
    read, searched, *others = (getattr(chat, field) for field in _SOURCE_FIELDS)
    file_ids = {*read, *searched}
    if chat.project_id or not file_ids or any(others):
        return
    fitting = (
        PersonalProject.active_objects.filter(user=chat.user, files__in=file_ids)
        .annotate(held=Count("files", distinct=True))
        .filter(held=len(file_ids))
    )
    for project in fitting:
        # The change names its project, so that needs a name of its own.
        if len(named(chat.user, PROJECT, project.name)) == 1:
            yield texts.chat_fits_project(
                chat.conversation_id, _chat_title(chat), project.name
            )


# --- Habits ----------------------------------------------------------------------


def _first_questions(user) -> QuerySet[Message]:
    """The question each recent chat began with."""
    return (
        Message.active_objects.filter(
            conversation__in=_chats(user).filter(
                created_at__gte=_days_ago(SUGGESTION_HABIT_DAYS)
            )
        )
        .exclude(sender_type=SenderType.AI_ASSISTANT)
        .order_by("conversation_id", "id")
        .distinct("conversation_id")
    )


def _repeated_question(scope: Scope) -> Iterator[Optional[Suggestion]]:
    """The question typed word for word in most chats, unless it is a prompt already.
    The database compares them; nothing else reads them."""
    shortest, longest = REPEATED_QUESTION_LENGTHS
    asked = _first_questions(scope.user).annotate(
        digest=MD5("message"), length=Length("message")
    )
    by_digest: Dict[str, List[int]] = defaultdict(list)
    for message_id, digest, length in asked.values_list("id", "digest", "length"):
        if shortest <= length <= longest:
            by_digest[digest].append(message_id)
    for messages in sorted(by_digest.values(), key=len, reverse=True):
        question = Message.active_objects.get(pk=messages[0]).message
        raised = texts.repeated_question(question, len(messages))
        if raised is None:
            return
        if not _is_saved(scope.user, question):
            yield raised
            return


def _is_saved(user, question: str) -> bool:
    return Prompt.active_objects.filter(
        user=user, content__icontains=question.strip()
    ).exists()


def _question_of(chat: Conversation) -> Iterator[Optional[Suggestion]]:
    """The open chat's own first question, when other chats began with it too."""
    asked = _first_questions(chat.user)
    own = asked.filter(conversation=chat).first()
    shortest, longest = REPEATED_QUESTION_LENGTHS
    if own is None or not shortest <= len(own.message) <= longest:
        return
    first = Message.active_objects.filter(pk__in=asked.values("pk"))
    times = first.filter(message=own.message).count()
    if not _is_saved(chat.user, own.message):
        yield texts.repeated_question(own.message, times)


def _repeated_tools(scope: Scope) -> Iterator[Optional[Suggestion]]:
    """The tools most recent chats have on, where no agent was picked."""
    recent = _chats(scope.user).filter(
        created_at__gte=_days_ago(SUGGESTION_HABIT_DAYS), selected_agent=None
    )
    setups = Counter(filter(any, recent.values_list(*_TOOL_SWITCHES)))
    for switches, chats in setups.most_common(1):
        tools = dict(zip(_TOOL_SWITCHES, switches))
        kept = {_AGENT_FIELDS.get(name, name): is_on for name, is_on in tools.items()}
        if not Agent.active_objects.filter(user=scope.user, **kept).exists():
            names = [
                str(_TOOL_SWITCHES[name]) for name, is_on in tools.items() if is_on
            ]
            yield texts.repeated_tools(names, chats)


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
    return next(free for free in names if not named(user, PROJECT, free))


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


def _files_unused(scope: Scope) -> Iterator[Optional[Suggestion]]:
    """Files that nothing of the user has used: no chat, project, graph or agent."""
    if not scope.flags.get(ENABLE_RAG):
        return
    files: Set[int] = set()
    folders: Set[int] = set()
    for read, searched, *in_folders in _chats(scope.user).values_list(
        "selected_file_ids",
        "selected_embedding_ids",
        "selected_folder_ids",
        "selected_read_folder_ids",
    ):
        files.update(read, searched)
        folders.update(*in_folders)
    unused = (
        File.active_objects.filter(
            user=scope.user,
            is_media=False,
            status=FileStatus.PROCESSED,
            chat_messages=None,
            personal_projects=None,
            knowledge_graphs=None,
            agent_content=None,
            agent_embeddings=None,
        )
        .exclude(Q(id__in=files) | Q(folders__id__in=folders))
        .order_by("-created_at")
    )
    yield texts.files_unused(list(unused.values_list("name", flat=True)))


# --- Knowledge graphs, research and workflows ------------------------------------


def _graphs_stopped(scope: Scope) -> Iterator[Suggestion]:
    if not scope.flags.get(ENABLE_RAG):
        return
    for graph in KnowledgeGraph.objects.filter(
        user=scope.user,
        status__in=(GraphStatus.FAILED, GraphStatus.AWAITING_APPROVAL),
    ):
        raised = (
            texts.graph_failed
            if graph.status == GraphStatus.FAILED
            else texts.graph_awaits_approval
        )
        yield raised(graph.id, graph.job_id, graph.name)


def _graphs_outdated(scope: Scope) -> Iterator[Suggestion]:
    if not scope.flags.get(ENABLE_RAG):
        return
    for graph in KnowledgeGraph.objects.filter(
        user=scope.user, status=GraphStatus.READY
    ).prefetch_related("unread_files"):
        unread = [file.id for file in graph.unread_files.all()]
        if unread:
            yield texts.graph_outdated(graph.id, graph.name, unread)


def _graphs_unused(scope: Scope) -> Iterator[Suggestion]:
    if not scope.flags.get(ENABLE_RAG):
        return
    used = {
        graph_id
        for graph_ids in _chats(scope.user)
        .exclude(selected_graph_ids=[])
        .values_list("selected_graph_ids", flat=True)
        for graph_id in graph_ids
    }
    # One with new documents has a suggestion of its own.
    unused = KnowledgeGraph.objects.filter(
        user=scope.user, status=GraphStatus.READY, unread_files=None
    ).exclude(id__in=used)
    for graph in unused.order_by("-created_at")[:1]:
        yield texts.graph_unused(graph.name)


def _folders_to_graph(scope: Scope) -> Iterator[Optional[Suggestion]]:
    """The largest folder none of whose documents is in a graph yet."""
    if not scope.flags.get(ENABLE_RAG):
        return
    ready = Q(
        files__status=FileStatus.PROCESSED,
        files__is_deleted=False,
        files__is_media=False,
    )
    folder = (
        Folder.objects.filter(user=scope.user)
        .exclude(files__knowledge_graphs__user=scope.user)
        .annotate(documents=Count("files", filter=ready, distinct=True))
        .order_by("-documents")
        .first()
    )
    if folder is not None:
        yield texts.folder_to_graph(folder.name, folder.documents)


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


def _workflows_one_by_one(scope: Scope) -> Iterator[Optional[Suggestion]]:
    """The workflow run most often, for someone who never ran a batch. The app offers
    batches with sources on, and not for a workflow that runs step by step."""
    if not scope.flags.get(ENABLE_RAG):
        return
    runs = WorkflowRun.active_objects.filter(user=scope.user)
    if runs.exclude(batch_run=None).exists():
        return
    finished = runs.filter(
        status=WorkflowRunStepStatus.COMPLETED,
        is_partial=False,
        workflow__kind=WorkflowKind.USER,
        workflow__is_deleted=False,
        workflow__manual_mode_enabled=False,
    )
    most = Counter(finished.values_list("workflow", flat=True)).most_common(1)
    for workflow_id, times in most:
        title = Workflow.active_objects.get(pk=workflow_id).title
        yield texts.workflow_one_by_one(title, times)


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
        things = _MADE_THERE.get(page.key)
        yield texts.page_tour(
            page.key,
            page.title,
            _chats(scope.user).count(),
            has_used_page=things is None or things(scope.user).exists(),
        )


# What a user has once they have used the page.
_MADE_THERE: Dict[str, Callable[[Any], QuerySet]] = {
    "projects": lambda user: PersonalProject.active_objects.filter(user=user),
    "files": lambda user: File.active_objects.filter(user=user, is_media=False),
    "knowledge_graphs": lambda user: KnowledgeGraph.objects.filter(user=user),
    "prompts": lambda user: Prompt.active_objects.filter(user=user),
    "agents": lambda user: Agent.active_objects.filter(user=user),
    "workflows": lambda user: Workflow.active_objects.filter(
        user=user, kind=WorkflowKind.USER
    ),
}


# What no page raises, because the user gets a notification the moment it happens.
ACCOUNT_RULES: Tuple[Rule, ...] = (
    _files_failed,
    _graphs_stopped,
    _workflows_failed,
    _wallet_low,
)

# What each page raises; any other page only offers its tour.
PAGE_RULES: Dict[str, Tuple[Rule, ...]] = {
    "conversation": (_open_chat,),
    "dashboard": (_research_to_review, _repeated_setup, _page_tour),
    "projects": (_repeated_setup, _chats_unsorted, _page_tour),
    "files": (_files_unsorted, _folders_to_graph, _files_unused, _page_tour),
    "knowledge_graphs": (
        _graphs_outdated,
        _graphs_unused,
        _folders_to_graph,
        _page_tour,
    ),
    "prompts": (_repeated_question, _page_tour),
    "agents": (_repeated_tools, _page_tour),
    "workflows": (_workflows_one_by_one, _page_tour),
    "research": (_research_to_review, _page_tour),
}
