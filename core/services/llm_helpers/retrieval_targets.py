"""
Retrieval persistence targets.

The RAG pipeline persists three things about a retrieval: citation
snippets, the retrieval trace, and the once-per-turn trace reset. Chat
persists them on a ``Message``; workflow steps on a ``WorkflowRunStep``.
A target wraps one of those hosts so ``run_document_search`` /
``run_library_search`` / the ``search_documents`` executor never care
which one they are writing to.

A target instance lives for one turn: ``begin_agentic_search`` clears the
trace exactly once even when the model searches repeatedly in a turn.
"""

import logging
from collections import Counter
from typing import Any, Dict, Optional, Tuple

from conversations.constants import ConversationSource
from conversations.models import Conversation, Snippet
from core.services.llm_helpers.db_helpers import (
    save_document_snippet,
    save_library_snippet,
    save_retrieval_trace,
)
from core.services.rag.dtos import CitationLedger, citation_source
from files.models import File
from workflows.models import WorkflowStepSnippet

logger = logging.getLogger(__name__)


def tags_given(conversation_id: Any) -> Tuple[Dict[Tuple[str, int], int], int]:
    """The tag of each passage the conversation was given, and the highest number used.

    Replies from before tags were saved numbered their passages from 1, each on its own.
    """
    rows = Snippet.active_objects.filter(
        message__conversation_id=conversation_id
    ).values_list(
        "message_id",
        "file_id",
        "library_id",
        "source_ref",
        "chunk_index",
        "citation_tag",
    )
    tags = {}
    untagged = Counter()
    for message_id, file_id, library_id, source_ref, chunk_index, tag in rows:
        if tag is None:
            untagged[message_id] += 1
        else:
            tags[citation_source(file_id, library_id, source_ref), chunk_index] = tag
    return tags, max([0, *tags.values(), *untagged.values()])


def shows_tags(conversation_id: Any) -> bool:
    """Socratic Bots answers read as plain chat, without [S#] tags."""
    source = (
        Conversation._base_manager.filter(pk=conversation_id)
        .values_list("source", flat=True)
        .first()
    )
    return source != ConversationSource.SOCRATIC_BOTS


class TransientRetrievalTarget:
    """Own citations when retrieval has no persisted chat or workflow host.

    ``citations`` is given when others number their passages for the same answer, as
    the seats of a panel do. Whoever shares it has already filled it.
    """

    def __init__(self, citations: Optional[CitationLedger] = None):
        self.citations = CitationLedger() if citations is None else citations
        self._is_shared = citations is not None
        self._agentic_reset_done = False

    def reset_trace(self):
        """Start a turn; reads the database, so call it from sync code."""
        if not self._is_shared:
            self.fill_citations()

    def fill_citations(self):
        self.citations.reset({})

    def begin_agentic_search(self):
        if not self._agentic_reset_done:
            self.reset_trace()
            self._agentic_reset_done = True

    def save_document_snippet(self, tag, chunk):
        pass

    def save_library_snippet(self, tag, chunk):
        pass

    def save_trace(self, payload):
        pass


class ChatRetrievalTarget(TransientRetrievalTarget):
    """Persists snippets and trace on a chat ``Message``."""

    def __init__(
        self, message: Any, citations: Optional[CitationLedger] = None
    ) -> None:
        super().__init__(citations)
        self.message = message
        self._agentic_reset_done = False

    def reset_trace(self) -> None:
        """In-memory clear; ``save_trace`` persists whatever comes next."""
        self.message.retrieval_trace = None
        super().reset_trace()

    def fill_citations(self) -> None:
        chat = self.message.conversation_id
        self.citations.reset(*tags_given(chat), show_tags=shows_tags(chat))

    def begin_agentic_search(self) -> None:
        """Clear the previous generation's trace, once per turn."""
        if self._agentic_reset_done:
            return
        self._agentic_reset_done = True
        self.reset_trace()

    def save_document_snippet(self, tag: int, chunk: Any) -> None:
        save_document_snippet(self.message, tag, chunk)

    def save_library_snippet(self, tag: int, chunk: Any) -> None:
        save_library_snippet(self.message, tag, chunk)

    def save_trace(self, payload: Any) -> None:
        save_retrieval_trace(self.message, payload)


class WorkflowRetrievalTarget(TransientRetrievalTarget):
    """Persists snippets and trace on a ``WorkflowRunStep``."""

    def __init__(
        self, run_step: Any, citations: Optional[CitationLedger] = None
    ) -> None:
        super().__init__(citations)
        self.run_step = run_step
        self._agentic_reset_done = False

    def reset_trace(self) -> None:
        self.run_step.retrieval_trace = None
        super().reset_trace()

    def begin_agentic_search(self) -> None:
        if self._agentic_reset_done:
            return
        self._agentic_reset_done = True
        self.reset_trace()

    def save_document_snippet(self, tag: int, chunk: Any) -> None:
        """Best-effort, never raises — mirrors the chat snippet helpers."""
        try:
            file = File.active_objects.get(id=int(chunk.file_id))
            WorkflowStepSnippet.active_objects.create(
                workflow_run_step=self.run_step,
                file=file,
                library=None,
                text=chunk.text,
                similarity_score=(
                    chunk.rerank_score
                    if chunk.rerank_score is not None
                    else chunk.score
                ),
                chunk_index=chunk.chunk_index,
            )
        except Exception as exc:
            logger.warning("Failed to save workflow document snippet: %s", exc)

    def save_library_snippet(self, tag: int, chunk: Any) -> None:
        try:
            WorkflowStepSnippet.active_objects.create(
                workflow_run_step=self.run_step,
                file=None,
                library=chunk.library,
                source_ref=chunk.source_ref,
                text=chunk.text,
                similarity_score=(
                    chunk.rerank_score
                    if chunk.rerank_score is not None
                    else chunk.score
                ),
                chunk_index=chunk.chunk_index,
            )
        except Exception as exc:
            logger.warning("Failed to save workflow library snippet: %s", exc)

    def save_trace(self, payload: Any) -> None:
        # save_retrieval_trace only touches ``retrieval_trace`` and
        # ``save(update_fields=...)`` — the same surface WorkflowRunStep has.
        save_retrieval_trace(self.run_step, payload)
