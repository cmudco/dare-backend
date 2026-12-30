"""Thread lifecycle and turn bookkeeping for the platform assistant."""

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Substr
from django.utils import timezone
from django.utils.translation import gettext as _

from assistant.constants import (
    CARD_RESULT_LENGTH,
    CARDS_REMEMBERED,
    HISTORY_MESSAGES,
    PROPOSE_CHANGES,
    THREAD_HISTORY_LIMIT,
    THREAD_PAYLOAD_MESSAGES,
    THREAD_TITLE_LENGTH,
    AssistantMessageStatus,
    AssistantRole,
    ProposalStatus,
)
from assistant.domain.prompt import HistoryTurn, about_news
from assistant.models import (
    AssistantKnowledgeSource,
    AssistantMessage,
    AssistantProposal,
    AssistantThread,
)
from conversations.models import LLM
from core.services.liveness import Liveness
from files.constants import FileStatus
from mcp.services.action_catalog import catalog
from notifications.models import Notification
from notifications.services import mark_read
from projects.models import PersonalProject

LIVE_SECONDS = 10
LIVE_REPLIES = Liveness(
    "assistant_reply", heartbeat_seconds=3, live_seconds=LIVE_SECONDS
)


class AssistantLimitReached(Exception):
    """The user has used today's assistant message budget."""


class AssistantUnavailable(Exception):
    """The assistant is not configured (no active model)."""


class AssistantThreadNotFound(Exception):
    """The thread, or the project or news it is about, is not there for the user."""


@dataclass(frozen=True)
class KnowledgeScope:
    """The ingested documentation files and the account that owns them."""

    file_ids: Tuple[int, ...]
    owner_id: int


@dataclass(frozen=True)
class Turn:
    question: AssistantMessage
    reply: AssistantMessage
    history: Tuple[HistoryTurn, ...]
    cards: Tuple[str, ...]
    project: Optional[PersonalProject]
    llm: LLM
    knowledge: Optional[KnowledgeScope]


def _take_turns(user) -> None:
    """Serialises one user's questions until the transaction ends, so that the daily
    budget holds."""
    get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)


def today_thread(user) -> AssistantThread:
    """The user's main thread, created on first use."""
    return AssistantThread.objects.get_or_create(user=user, is_today=True)[0]


def project_thread(user, project_id: int) -> AssistantThread:
    """The channel of one of the user's projects, created on first use."""
    project = PersonalProject.active_objects.filter(user=user, pk=project_id).first()
    if project is None:
        raise AssistantThreadNotFound()
    return AssistantThread.objects.get_or_create(user=user, project=project)[0]


def new_chat(user) -> AssistantThread:
    """An empty chat, listed once it has a question."""
    return AssistantThread.objects.create(user=user)


def user_thread(user, thread_id: int) -> AssistantThread:
    thread = AssistantThread.active_objects.filter(user=user, pk=thread_id).first()
    if thread is None:
        raise AssistantThreadNotFound()
    return thread


def recent_threads(user) -> QuerySet:
    """The user's chats and project channels that have messages, most recently active
    first, titled by their first question."""
    first_question = (
        AssistantMessage.active_objects.filter(
            thread=OuterRef("pk"), role=AssistantRole.USER
        )
        .order_by("created_at", "id")
        .values("content")[:1]
    )
    return (
        AssistantThread.active_objects.filter(user=user, is_today=False)
        .exclude(project__is_deleted=True)
        .annotate(
            last_message_at=Max("messages__created_at"),
            title=Substr(Subquery(first_question), 1, THREAD_TITLE_LENGTH),
        )
        .filter(last_message_at__isnull=False)
        .order_by("-last_message_at")[:THREAD_HISTORY_LIMIT]
    )


def recent_messages(thread: AssistantThread) -> List[AssistantMessage]:
    """The thread as a browser that has just opened it sees it.

    An answer that nobody is writing any more was cut off, for example by a restart.
    A new one has its first beat only after it is saved.
    """
    streaming = AssistantMessage.active_objects.filter(
        thread=thread,
        status=AssistantMessageStatus.STREAMING,
        created_at__lt=timezone.now() - timedelta(seconds=LIVE_SECONDS),
    )
    being_written = LIVE_REPLIES.running(streaming.values_list("pk", flat=True))
    streaming.exclude(pk__in=being_written).update(status=AssistantMessageStatus.FAILED)
    newest = (
        AssistantMessage.active_objects.filter(thread=thread)
        .select_related("notification")
        .prefetch_related("proposals")
        .order_by("-created_at", "-id")[:THREAD_PAYLOAD_MESSAGES]
    )
    return list(newest)[::-1]


def messages_used_today(user) -> int:
    return AssistantMessage.active_objects.filter(
        thread__user=user,
        role=AssistantRole.USER,
        created_at__date=timezone.localdate(),
    ).count()


def usage(user) -> Dict[str, int]:
    return {
        "used_today": messages_used_today(user),
        "daily_limit": settings.ASSISTANT_DAILY_MESSAGE_LIMIT,
    }


def knowledge_scope() -> Optional[KnowledgeScope]:
    """Searchable documentation, or None when none is ingested yet."""
    rows = AssistantKnowledgeSource.active_objects.filter(
        file__is_active=True,
        file__is_deleted=False,
        file__status=FileStatus.PROCESSED,
    ).values_list("file_id", "file__user_id")
    if not rows:
        return None
    owners = {owner_id for _file_id, owner_id in rows}
    if len(owners) > 1:
        # AssistantKnowledgeSource.clean() prevents this through the admin.
        raise AssistantUnavailable(
            "Assistant knowledge files belong to more than one account."
        )
    return KnowledgeScope(
        file_ids=tuple(sorted(file_id for file_id, _owner_id in rows)),
        owner_id=owners.pop(),
    )


def assistant_llm() -> LLM:
    llm = LLM.objects.filter(
        identifier=settings.ASSISTANT_MODEL_IDENTIFIER, is_active=True
    ).first()
    if llm is None:
        raise AssistantUnavailable(
            f"Assistant model {settings.ASSISTANT_MODEL_IDENTIFIER!r} is not active."
        )
    return llm


def begin_turn(
    user,
    thread_id: int,
    question: str,
    page_path: str,
    notification_id: Optional[int] = None,
) -> Turn:
    """Record the question and an empty streaming reply, within budget.

    Asking about a piece of news deals with it, so it stops asking for the user.
    """
    llm = assistant_llm()
    knowledge = knowledge_scope()
    with transaction.atomic():
        _take_turns(user)
        thread = user_thread(user, thread_id)
        news = _news(user, notification_id) if notification_id else None
        if messages_used_today(user) >= settings.ASSISTANT_DAILY_MESSAGE_LIMIT:
            raise AssistantLimitReached(
                _("You have used today's assistant messages. Try again tomorrow.")
            )
        history, cards = _history(thread), _cards(thread)
        asked = AssistantMessage.active_objects.create(
            thread=thread,
            role=AssistantRole.USER,
            content=question,
            page_path=page_path,
            notification=news,
        )
        if news is not None:
            mark_read(user, news)
        reply = AssistantMessage.active_objects.create(
            thread=thread,
            role=AssistantRole.ASSISTANT,
            status=AssistantMessageStatus.STREAMING,
            llm=llm,
        )
    return Turn(
        question=asked,
        reply=reply,
        history=history,
        cards=cards,
        project=thread.project,
        llm=llm,
        knowledge=knowledge,
    )


def _news(user, notification_id: int) -> Notification:
    news = Notification.active_objects.filter(
        Q(user=user) | Q(user=None), pk=notification_id
    ).first()
    if news is None:
        raise AssistantThreadNotFound()
    return news


def prompt_text(message: AssistantMessage) -> str:
    """The message as the model reads it, after the news a question is about."""
    news = message.notification
    if news is None:
        return message.content
    return about_news(
        message.content,
        title=news.title,
        message=news.message,
        path=news.action_url or "",
    )


def _history(thread: AssistantThread) -> Tuple[HistoryTurn, ...]:
    """Prior answered exchanges; failed or empty replies are left out."""
    newest = (
        AssistantMessage.active_objects.filter(thread=thread)
        .select_related("notification")
        .exclude(content="")
        .exclude(status=AssistantMessageStatus.FAILED)
        .order_by("-created_at", "-id")[:HISTORY_MESSAGES]
    )
    return tuple(
        HistoryTurn(role=message.role, content=prompt_text(message))
        for message in list(newest)[::-1]
    )


def _cards(thread: AssistantThread) -> Tuple[str, ...]:
    """The latest cards of the thread and what became of each: the user presses
    their buttons without telling the model."""
    newest = AssistantProposal.active_objects.filter(message__thread=thread).order_by(
        "-id"
    )[:CARDS_REMEMBERED]
    lines = []
    for card in list(newest)[::-1]:
        run = card.plan["actions"][0].get("run")
        made = (
            f"; made {json.dumps(run['result'])[:CARD_RESULT_LENGTH]}"
            if run and run["result"] and card.status == ProposalStatus.APPLIED
            else ""
        )
        lines.append(f"{card.summary}: {card.get_status_display().lower()}{made}")
    return tuple(lines)


def _decision(card: AssistantProposal) -> Tuple[str, ...]:
    """What the card decides. A turn has one plan of changes, and one card for each
    other thing to do to each thing."""
    run = card.plan["actions"][0].get("run")
    if run is None:
        return (PROPOSE_CHANGES,)
    action = catalog().actions[run["action"]]
    about = [
        str(run["inputs"][name])
        for name, spec in action.inputs.items()
        if name in action.path_inputs or (spec.kind and spec.required)
    ]
    return run["action"], card.summary, *about


def _keep_final_cards(
    reply: AssistantMessage, tool_calls: List[Dict[str, Any]]
) -> None:
    """Put the cards of a turn on its reply. One that the model made again, to
    correct it, replaces the earlier one: both would look equally valid."""
    made = AssistantProposal.active_objects.filter(
        pk__in=[call["proposal_id"] for call in tool_calls if "proposal_id" in call],
        user_id=reply.thread.user_id,
    )
    final = {_decision(card): card.pk for card in made.order_by("pk")}
    made.exclude(pk__in=final.values()).delete()
    made.update(message=reply)


def finish_turn(
    reply: AssistantMessage,
    *,
    text: str,
    status: str,
    token_usage: Optional[Dict[str, Any]],
    tool_calls: List[Dict[str, Any]],
) -> AssistantMessage:
    usage_totals = token_usage or {}
    _keep_final_cards(reply, tool_calls)
    reply.content = text
    reply.status = status
    reply.tool_calls = tool_calls
    reply.input_tokens = usage_totals.get("input_tokens") or 0
    reply.output_tokens = usage_totals.get("output_tokens") or 0
    reply.save(
        update_fields=[
            "content",
            "status",
            "tool_calls",
            "input_tokens",
            "output_tokens",
            "updated_at",
        ]
    )
    return reply
