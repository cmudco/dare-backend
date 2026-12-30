"""What Ask DARE raises without being asked: its wording and its thresholds.

Each function takes facts the service has already read and returns a
suggestion, or None when there is nothing worth raising. ``subject`` names the
exact occurrence, so an answer to one failure does not hide the next.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Optional, Sequence

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from assistant.constants import (
    GRAPH_WORTHY_FILES,
    HEAVY_PROMPT_MIN_REPLIES,
    HEAVY_PROMPT_TOKENS,
    LONG_CHAT_MESSAGES,
    NEW_ACCOUNT_CHATS,
    REPEATED_QUESTION_CHATS,
    REPEATED_RUNS,
    REPEATED_TOOLS_CHATS,
    UNSORTED_CHATS,
    UNSORTED_FILES,
    UNUSED_FILES,
    ProposalActionType,
    SuggestionActionType,
    SuggestionKind,
    SuggestionLevel,
)
from billing.constants import LOW_WALLET_USD
from projects.constants import PROJECT_NAME_MAX_LENGTH

# The subject of an idea that rests as a whole: after "Not now", the next graph or
# question of the same kind would be the same idea again.
ANY = "all"
QUOTE_LENGTH = 60


@dataclass(frozen=True)
class SuggestionAction:
    """``target`` is the question to ask, the path to open or the tour to start;
    a PREPARE action carries the change ``plan`` instead."""

    type: str
    label: str
    target: str = ""
    plan: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class Suggestion:
    kind: str
    subject: str
    level: str
    title: str
    detail: str
    action: SuggestionAction


def _ask(label: str, question: str) -> SuggestionAction:
    return SuggestionAction(SuggestionActionType.ASK, label, question)


def _open(label: str, path: str) -> SuggestionAction:
    return SuggestionAction(SuggestionActionType.OPEN, label, path)


def _prepare(label: str, summary: str, change: Dict[str, Any]) -> SuggestionAction:
    plan = {"summary": summary, "actions": [change]}
    return SuggestionAction(SuggestionActionType.PREPARE, label, plan=plan)


def _thousands(tokens: int) -> str:
    return f"{round(tokens / 1000)}k"


def heavy_sources(
    conversation_id: str, chat_title: str, document_tokens: int, replies: int
) -> Optional[Suggestion]:
    if document_tokens < HEAVY_PROMPT_TOKENS or replies < HEAVY_PROMPT_MIN_REPLIES:
        return None
    return Suggestion(
        kind=SuggestionKind.HEAVY_SOURCES,
        subject=conversation_id,
        level=SuggestionLevel.IMPORTANT,
        title=_("This chat can use far fewer tokens"),
        detail=_(
            "Your documents are read in full, which adds about {tokens} tokens to "
            "each message. Searching them sends only the passages that matter."
        ).format(tokens=_thousands(document_tokens)),
        action=_prepare(
            _("Switch to search"),
            # Names its chat: later questions in the thread may be about another.
            _(
                "Search the documents of “{chat}” instead of reading them in full"
            ).format(chat=chat_title),
            {
                "type": ProposalActionType.SEARCH_FILES_IN_CHATS.value,
                "conversation_ids": [conversation_id],
            },
        ),
    )


def long_chat(
    conversation_id: str, prompt_tokens: int, messages: int
) -> Optional[Suggestion]:
    if prompt_tokens < HEAVY_PROMPT_TOKENS or messages < LONG_CHAT_MESSAGES:
        return None
    return Suggestion(
        kind=SuggestionKind.LONG_CHAT,
        subject=conversation_id,
        level=SuggestionLevel.TIP,
        title=_("This chat has grown long"),
        detail=_(
            "Earlier messages are sent again with each new one, about {tokens} "
            "tokens now. A new chat for a new topic costs less."
        ).format(tokens=_thousands(prompt_tokens)),
        action=_ask(
            _("What are my options?"),
            _("This chat has grown long. How do I keep its cost down?"),
        ),
    )


def graph_fits_chat(
    conversation_id: str, chat_title: str, graph_id: int, name: str
) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.GRAPH_FITS_CHAT,
        subject=f"{conversation_id}:{graph_id}",
        level=SuggestionLevel.TIP,
        title=_("Your graph “{name}” covers these documents").format(name=name),
        detail=_("Use it here to ask how people, places and events connect."),
        action=_prepare(
            _("Use the graph"),
            _("Use the graph “{name}” in “{chat}”").format(name=name, chat=chat_title),
            {
                "type": ProposalActionType.ADD_GRAPH_TO_CHATS.value,
                "name": name,
                "conversation_ids": [conversation_id],
            },
        ),
    )


def repeated_setup(
    subject: str,
    conversation_ids: Sequence[str],
    file_ids: Sequence[int],
    project: str,
) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.REPEATED_SETUP,
        subject=subject,
        level=SuggestionLevel.TIP,
        title=_("You picked the same sources in {count} chats").format(
            count=len(conversation_ids)
        ),
        detail=_(
            "A project keeps those chats together and gives every new one the "
            "same sources."
        ),
        action=_prepare(
            _("Make a project"),
            _("Put {count} chats and their shared sources in a project").format(
                count=len(conversation_ids)
            ),
            {
                "type": ProposalActionType.ADD_TO_PROJECT.value,
                "name": project,
                "conversation_ids": list(conversation_ids),
                "file_ids": list(file_ids),
            },
        ),
    )


def project_name(file_name: str) -> str:
    """A readable project name from a source: "Paul_Barnwell.md" -> "Paul Barnwell"."""
    stem = re.sub(r"\.\w{1,5}$", "", file_name)
    words = " ".join(re.split(r"[_\s]+", stem)).strip()
    # Leaves room for the number that tells two projects apart.
    return (words or _("Shared sources"))[: PROJECT_NAME_MAX_LENGTH - 4]


def chat_fits_project(conversation_id: str, chat_title: str, name: str) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.CHAT_FITS_PROJECT,
        # A "no" is about the chat, whichever other project would fit too.
        subject=conversation_id,
        level=SuggestionLevel.TIP,
        title=_("This chat fits your project “{name}”").format(name=name),
        detail=_(
            "It uses the project's files. In there, it stays with the other chats "
            "about them."
        ),
        action=_prepare(
            _("Move it there"),
            _("Put “{chat}” in the project “{name}”").format(
                chat=chat_title, name=name
            ),
            {
                "type": ProposalActionType.ADD_TO_PROJECT.value,
                "name": name,
                "conversation_ids": [conversation_id],
            },
        ),
    )


def repeated_question(question: str, chats: int) -> Optional[Suggestion]:
    if chats < REPEATED_QUESTION_CHATS:
        return None
    return Suggestion(
        kind=SuggestionKind.REPEATED_QUESTION,
        subject=ANY,
        level=SuggestionLevel.TIP,
        title=_("You began {count} chats with the same question").format(count=chats),
        detail=_(
            "“{question}” As a saved prompt, it sets up a chat and you only add what "
            "is new."
        ).format(question=_quoted(question)),
        action=_ask(
            _("Save as prompt"),
            _("Save this as a prompt I can pick in chats:\n\n{question}").format(
                question=question
            ),
        ),
    )


def _quoted(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= QUOTE_LENGTH else f"{text[:QUOTE_LENGTH].rstrip()}…"


def repeated_tools(tools: Sequence[str], chats: int) -> Optional[Suggestion]:
    if chats < REPEATED_TOOLS_CHATS:
        return None
    switched_on = ", ".join(tools)
    return Suggestion(
        kind=SuggestionKind.REPEATED_TOOLS,
        subject=ANY,
        level=SuggestionLevel.TIP,
        title=_("{count} recent chats have {tools} on").format(
            count=chats, tools=switched_on
        ),
        detail=_("An agent keeps those tools, a model and a prompt ready to pick."),
        action=_ask(
            _("Make an agent"),
            _("Set me up with an agent that has {tools} on").format(tools=switched_on),
        ),
    )


def files_unused(names: Sequence[str]) -> Optional[Suggestion]:
    """``names`` are all of them, the newest first."""
    if len(names) < UNUSED_FILES:
        return None
    newest = ", ".join(f"“{name}”" for name in names[:UNUSED_FILES])
    return Suggestion(
        kind=SuggestionKind.FILES_UNUSED,
        subject=ANY,
        level=SuggestionLevel.TIP,
        title=_("No chat has used {count} of your files yet").format(count=len(names)),
        detail=_("I can tell you what is in the newest and what to do with them."),
        action=_ask(
            _("What's in them?"),
            _("What is in {files}, and what could I do with them?").format(
                files=newest
            ),
        ),
    )


def files_failed(count: int, latest: Optional[datetime]) -> Optional[Suggestion]:
    if latest is None:
        return None
    return Suggestion(
        kind=SuggestionKind.FILES_FAILED,
        subject=latest.isoformat(),
        level=SuggestionLevel.IMPORTANT,
        title=ngettext(
            "{count} file couldn't be processed",
            "{count} files couldn't be processed",
            count,
        ).format(count=count),
        detail=_(
            "Chats can't use that content yet. I can tell you why and what to do."
        ),
        action=_ask(
            _("See why"), _("Which of my files failed, and how do I fix them?")
        ),
    )


def files_unsorted(count: int) -> Optional[Suggestion]:
    if count < UNSORTED_FILES:
        return None
    return Suggestion(
        kind=SuggestionKind.FILES_UNSORTED,
        subject="all",
        level=SuggestionLevel.TIP,
        title=_("{count} files have no folder or tag").format(count=count),
        detail=_("I can suggest folders. You can undo any of them."),
        action=_ask(_("Suggest folders"), _("Organise my files into folders")),
    )


def chats_unsorted(count: int) -> Optional[Suggestion]:
    if count < UNSORTED_CHATS:
        return None
    return Suggestion(
        kind=SuggestionKind.CHATS_UNSORTED,
        subject="all",
        level=SuggestionLevel.TIP,
        title=_("{count} chats aren't in a project").format(count=count),
        detail=_("I can group the related ones. You can undo any of it."),
        action=_ask(_("Suggest projects"), _("Sort my chats into projects")),
    )


def graph_failed(graph_id: int, job_id: str, name: str) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.GRAPH_FAILED,
        subject=f"{graph_id}:{job_id}",
        level=SuggestionLevel.IMPORTANT,
        title=_("Your graph “{name}” stopped").format(name=name),
        detail=_("I can tell you why and what to do next."),
        action=_ask(
            _("See why"),
            _("Why did my knowledge graph “{name}” fail?").format(name=name),
        ),
    )


def graph_awaits_approval(graph_id: int, job_id: str, name: str) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.GRAPH_AWAITS_APPROVAL,
        subject=f"{graph_id}:{job_id}",
        level=SuggestionLevel.IMPORTANT,
        title=_("Your graph “{name}” is waiting for you").format(name=name),
        detail=_("Check the cost and approve it to read the relationships."),
        action=_open(_("Review the cost"), f"/knowledge-graphs/{graph_id}"),
    )


def graph_outdated(graph_id: int, name: str, unread: Sequence[int]) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.GRAPH_OUTDATED,
        subject=f"{graph_id}:{max(unread)}",
        level=SuggestionLevel.TIP,
        title=ngettext(
            "{count} new document isn't in “{name}” yet",
            "{count} new documents aren't in “{name}” yet",
            len(unread),
        ).format(count=len(unread), name=name),
        detail=_("Their relationships haven't been read, so answers may miss them."),
        action=_open(_("Open the graph"), f"/knowledge-graphs/{graph_id}"),
    )


def graph_unused(name: str) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.GRAPH_UNUSED,
        subject=ANY,
        level=SuggestionLevel.TIP,
        title=_("No chat uses your graph “{name}” yet").format(name=name),
        detail=_("Ask it how the people, places and events in it connect."),
        action=_ask(
            _("Start a chat"),
            _("Start a chat with my knowledge graph “{name}”").format(name=name),
        ),
    )


def folder_to_graph(name: str, documents: int) -> Optional[Suggestion]:
    if documents < GRAPH_WORTHY_FILES:
        return None
    return Suggestion(
        kind=SuggestionKind.FOLDER_TO_GRAPH,
        subject=ANY,
        level=SuggestionLevel.TIP,
        title=_("Your folder “{name}” could be a graph").format(name=name),
        detail=_(
            "A knowledge graph shows which people and places come up together in its "
            "{count} documents. That part is free."
        ).format(count=documents),
        action=_ask(
            _("Build the graph"),
            _("Build a knowledge graph from my folder “{name}”").format(name=name),
        ),
    )


def research_to_review(
    project_id: int, title: str, count: int, newest_id: int
) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.RESEARCH_TO_REVIEW,
        subject=f"{project_id}:{newest_id}",
        level=SuggestionLevel.TIP,
        title=ngettext(
            "{count} finding is ready for your review",
            "{count} findings are ready for your review",
            count,
        ).format(count=count),
        detail=_("They are waiting in “{title}”.").format(title=title),
        action=_open(_("Review"), f"/research/{project_id}"),
    )


def workflow_failed(run_id: int, title: str) -> Suggestion:
    return Suggestion(
        kind=SuggestionKind.WORKFLOW_FAILED,
        subject=str(run_id),
        level=SuggestionLevel.IMPORTANT,
        title=_("“{title}” didn't finish").format(title=title),
        detail=_("I can tell you which step failed and what to change."),
        action=_ask(
            _("See why"),
            _("Why did my workflow “{title}” fail, and how do I fix it?").format(
                title=title
            ),
        ),
    )


def workflow_one_by_one(title: str, runs: int) -> Optional[Suggestion]:
    if runs < REPEATED_RUNS:
        return None
    return Suggestion(
        kind=SuggestionKind.WORKFLOW_ONE_BY_ONE,
        subject=ANY,
        level=SuggestionLevel.TIP,
        # Many a workflow has no name.
        title=(
            _("You ran “{title}” {count} times, one by one")
            if title
            else _("You ran one workflow {count} times, one by one")
        ).format(title=title, count=runs),
        detail=_("A batch runs it over many files and tells you when it is done."),
        action=_ask(
            _("Show me how"),
            (
                _("How do I run my workflow “{title}” as a batch?")
                if title
                else _("How do I run a workflow as a batch?")
            ).format(title=title),
        ),
    )


def wallet_low(balance: Decimal, today: date) -> Optional[Suggestion]:
    if balance >= LOW_WALLET_USD:
        return None
    year, week, _weekday = today.isocalendar()
    return Suggestion(
        kind=SuggestionKind.WALLET_LOW,
        # A wallet that stays low is worth raising again, but not every day.
        subject=f"{year}-{week}",
        level=SuggestionLevel.IMPORTANT,
        title=(
            _("Your wallet is down to ${balance}").format(balance=f"{balance:.2f}")
            if balance > 0
            else _("Your wallet is empty")
        ),
        detail=_("Chats billed to it need credit. I can show you how to spend less."),
        action=_ask(
            _("Help me spend less"),
            _("My wallet is almost empty. How do I add funds and spend less?"),
        ),
    )


def page_tour(
    tour_key: str, page_title: str, chats: int, has_used_page: bool
) -> Optional[Suggestion]:
    if chats >= NEW_ACCOUNT_CHATS and has_used_page:
        return None
    return Suggestion(
        kind=SuggestionKind.PAGE_TOUR,
        subject=tour_key,
        level=SuggestionLevel.TIP,
        title=_("New to {page}?").format(page=page_title.rpartition(": ")[2]),
        detail=_("A short tour shows what each part does."),
        action=SuggestionAction(
            SuggestionActionType.TOUR, _("Show me around"), tour_key
        ),
    )
