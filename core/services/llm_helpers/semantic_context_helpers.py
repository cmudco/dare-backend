"""
Semantic Context Helpers Module

Async functions for retrieving and adding semantic document context
to LLM message arrays via vector similarity search.
"""

import logging
from typing import Any, Dict, List, Optional, Sequence

from asgiref.sync import sync_to_async

from conversations.constants import RagMode
from core.services.document_processor import DocumentProcessor
from core.services.rag import (
    ContextAssembler,
    RetrievalRequest,
    RetrievedChunk,
    build_pipeline,
)
from core.services.rag.dtos import CitationLedger
from libraries.services.library_search import search_libraries

from .db_helpers import (
    get_files_from_folders,
    get_files_from_tags,
    get_live_file_ids_by_owner,
)
from .retrieval_targets import (
    ChatRetrievalTarget,
    TransientRetrievalTarget,
    WorkflowRetrievalTarget,
)

logger = logging.getLogger(__name__)


async def collect_embedding_file_ids(
    embedding_ids: Optional[List[int]],
    tag_ids: Optional[List[int]],
    folder_ids: Optional[List[int]],
    user_id: Optional[int],
    file_owner_id: Optional[int],
) -> Dict[int, List[int]]:
    """
    Collect all file IDs for embedding search from various sources.

    Aggregates file IDs from:
    - Direct embedding_ids
    - Files associated with tag_ids
    - Files in folder_ids

    Args:
        embedding_ids: Direct file IDs to include
        tag_ids: Tag IDs to fetch files from
        folder_ids: Folder IDs to fetch files from
        user_id: User ID for filtering
        file_owner_id: Another user whose files the turn may search

    Returns:
        File IDs to search, by owner: each owner's files are in their own index
    """
    all_file_ids = set(embedding_ids or ())

    if tag_ids:
        tagged_file_ids = await get_files_from_tags(tag_ids, user_id)
        all_file_ids.update(tagged_file_ids)

    if folder_ids:
        folder_file_ids = await get_files_from_folders(folder_ids, user_id)
        all_file_ids.update(folder_file_ids)

    # Chats keep the ids they were given; a file deleted since must not answer.
    return await get_live_file_ids_by_owner(all_file_ids, (user_id, file_owner_id))


async def add_semantic_context_to_messages(
    document_processor: DocumentProcessor,
    messages: List[Dict[str, str]],
    query: str,
    embedding_ids: Optional[List[int]],
    tag_ids: Optional[List[int]],
    folder_ids: Optional[List[int]],
    library_ids: Optional[List[int]],
    user_id: Optional[int],
    payer_bot_id: Optional[int],
    file_owner_id: Optional[int],
    is_socratic_mode: bool,
    similarity_threshold: float,
    max_context_snippets: int,
    rag_mode: str = RagMode.ADVANCED,
    message_obj: Optional[Any] = None,
    workflow_run_step_obj: Optional[Any] = None,
    citations: Optional[CitationLedger] = None,
    recent_turns: Sequence[str] = (),
    graph_ids: Sequence[int] = (),
) -> List[str]:
    """
    Add semantic search results to messages array.

    Performs vector similarity search on documents and appends
    relevant context to the messages list.

    Returns:
        Descriptions of any retrieval failures. Empty means every configured
        source was searched successfully — which is not the same as finding
        nothing, and callers are expected to keep the two apart when they
        report what happened.

    Args:
        document_processor: DocumentProcessor instance for vector search
        messages: Messages list to append to (modified in place)
        query: User's message to search against
        embedding_ids: Direct file IDs
        tag_ids: Tag IDs for file lookup
        folder_ids: Folder IDs for file lookup
        graph_ids: Knowledge graphs whose relationships retrieval may use
        user_id: Current user ID
        file_owner_id: Another user whose files the turn may search
        is_socratic_mode: Whether Socratic mode is enabled
        similarity_threshold: Base similarity threshold
        max_context_snippets: Max number of snippets to retrieve
        rag_mode: Retrieval mode for shared library context
        message_obj: Optional message for snippet tracking
        workflow_run_step_obj: Optional workflow step for snippet tracking
        citations: Passage numbers shared with the others who work on this answer
    """
    failures: List[str] = []

    if not (embedding_ids or tag_ids or folder_ids or library_ids):
        return failures

    # Agentic mode: retrieval happens on demand through the search_documents
    # tool — nothing is pre-injected, and the tool executor owns the trace
    # lifecycle for the turn.
    if rag_mode == RagMode.AGENTIC:
        return failures

    # Fresh turn: documents and libraries each save their own trace below, and
    # save_trace appends to whatever is on the host — so clear any trace left
    # from a previous generation of this turn first.
    target = TransientRetrievalTarget()
    if message_obj is not None:
        target = ChatRetrievalTarget(message_obj, citations)
    elif workflow_run_step_obj is not None:
        target = WorkflowRetrievalTarget(workflow_run_step_obj, citations)
    await sync_to_async(target.reset_trace)()

    effective_threshold = 0.05 if is_socratic_mode else similarity_threshold

    # --- Documents (embeddings / tags / folders) ---
    files_by_owner = await collect_embedding_file_ids(
        embedding_ids, tag_ids, folder_ids, user_id, file_owner_id
    )
    contexts: List[str] = []
    for owner_id, owner_file_ids in files_by_owner.items():
        # Each retrieval path owns client initialization and failure reporting.
        # Eager initialization here can fail before those guards and leave the
        # processor's owner changed even though its client was never created.

        # Advanced mode routes retrieval through the full RAG pipeline
        # (query analysis -> hybrid -> rerank -> grounding -> trace) — the same
        # treatment shared libraries get, for chat turns and workflow steps
        # alike. Naive mode keeps the plain hybrid search.
        if rag_mode in (RagMode.ADVANCED, RagMode.GRAPH):
            contexts.extend(
                await _search_documents_for_query(
                    document_processor,
                    query,
                    owner_file_ids,
                    owner_id,
                    user_id,
                    payer_bot_id,
                    max_context_snippets,
                    effective_threshold,
                    target,
                    failures,
                    recent_turns,
                    force_graph=rag_mode == RagMode.GRAPH,
                    graph_ids=graph_ids,
                )
            )
        else:
            contexts.append(
                await document_processor.search_similar_documents(
                    query_text=query,
                    file_ids=owner_file_ids,
                    user_id=owner_id,
                    top_k=max_context_snippets,
                    similarity_threshold=effective_threshold,
                    message_obj=message_obj,
                    workflow_run_step_obj=workflow_run_step_obj,
                    failures=failures,
                    citations=target.citations,
                )
            )

    context = "\n\n".join(contexts).strip()
    if context:
        messages.append(
            {
                "role": "user",
                "content": target.citations.context_heading(
                    "Relevant context from documents"
                )
                + context,
            }
        )

    # --- Shared libraries (dedicated, un-scoped corpora; no user filter) ---
    if library_ids:
        library_snippets = await _search_libraries_for_query(
            document_processor,
            query,
            library_ids,
            user_id,
            payer_bot_id,
            max_context_snippets,
            rag_mode,
            target,
            failures,
        )
        if library_snippets:
            joined = "\n\n".join(library_snippets)
            messages.append(
                {
                    "role": "user",
                    "content": target.citations.context_heading(
                        "Relevant context from shared libraries"
                    )
                    + joined,
                }
            )

    return failures


def run_library_search(
    document_processor: DocumentProcessor,
    query: str,
    library_ids: List[int],
    payer_user_id: Optional[int],
    payer_bot_id: Optional[int],
    max_context_snippets: int,
    target: Optional[Any],
) -> List[str]:
    """Thin entry: delegate to the RAG pipeline; persist library citation snippets.

    All heavy lifting (query analysis, hybrid retrieve, rerank, conditional MMR,
    grounding, [S#] assembly) lives in ``core.services.rag``. ``target`` is a
    retrieval target (``retrieval_targets``) or None to skip persistence.
    """
    request = RetrievalRequest(
        query=query,
        top_k=max_context_snippets,
        library_ids=tuple(library_ids),
        payer_user_id=payer_user_id,
        payer_bot_id=payer_bot_id,
        trace=True,
        citations=target.citations if target is not None else None,
    )
    pipeline = build_pipeline("library", document_processor.openai_client)

    def _persist(tag, chunk) -> None:
        if target:
            target.save_library_snippet(tag, chunk)

    result = pipeline.run(request, on_keep=_persist)
    if target and result.trace:
        payload = result.trace.to_payload()
        payload["source"] = "libraries"
        target.save_trace(payload)
    return result.blocks


def run_document_search(
    document_processor: DocumentProcessor,
    query: str,
    file_ids: List[int],
    vector_user_id: Optional[int],
    payer_user_id: Optional[int],
    payer_bot_id: Optional[int],
    max_context_snippets: int,
    similarity_threshold: float,
    target: Optional[Any],
    recent_turns: Sequence[str] = (),
    force_graph: bool = False,
    graph_ids: Sequence[int] = (),
) -> List[str]:
    """Advanced-mode document retrieval: the library pipeline, pointed at files.

    Same stages, same trace; only the retriever differs. Advanced retrieval
    deliberately skips the raw hybrid-score cutoff so the reranker sees the
    full candidate pool. The pipeline still limits the final context to top-k.

    ``similarity_threshold`` remains in the signature for compatibility with
    callers shared with Naive RAG, where the threshold is still applied.
    """
    request = RetrievalRequest(
        query=query,
        top_k=max_context_snippets,
        file_ids=tuple(file_ids),
        graph_ids=tuple(graph_ids),
        user_id=vector_user_id,
        payer_user_id=payer_user_id,
        payer_bot_id=payer_bot_id,
        similarity_threshold=0.0,
        trace=True,
        citations=target.citations if target is not None else None,
        recent_turns=tuple(recent_turns),
        force_graph=force_graph,
    )
    pipeline = build_pipeline("document", document_processor.openai_client)

    def _persist(tag, chunk) -> None:
        if target:
            target.save_document_snippet(tag, chunk)

    result = pipeline.run(request, on_keep=_persist)
    if target and result.trace:
        payload = result.trace.to_payload()
        payload["source"] = "documents"
        target.save_trace(payload)
    return result.blocks


async def _search_documents_for_query(
    document_processor: DocumentProcessor,
    query: str,
    file_ids: List[int],
    vector_user_id: Optional[int],
    payer_user_id: Optional[int],
    payer_bot_id: Optional[int],
    max_context_snippets: int,
    similarity_threshold: float,
    target: Optional[Any],
    failures: Optional[List[str]] = None,
    recent_turns: Sequence[str] = (),
    force_graph: bool = False,
    graph_ids: Sequence[int] = (),
) -> List[str]:
    """Async wrapper — document search touches the ORM and opens vector clients.

    A failure degrades to "no context" rather than killing the turn, but it is
    recorded in ``failures`` so the trace can say the search broke instead of
    reporting an honest-looking zero.
    """
    try:
        return await sync_to_async(run_document_search)(
            document_processor,
            query,
            file_ids,
            vector_user_id,
            payer_user_id,
            payer_bot_id,
            max_context_snippets,
            similarity_threshold,
            target,
            recent_turns,
            force_graph,
            graph_ids,
        )
    except Exception as exc:
        logger.exception("Document context retrieval failed: %s", exc)
        if failures is not None:
            failures.append(f"documents: {exc}")
        return []


def _run_naive_library_search(
    document_processor: DocumentProcessor,
    query: str,
    library_ids: List[int],
    max_context_snippets: int,
    target: Optional[Any],
) -> List[str]:
    """Dense-only shared-library lookup for baseline RAG mode."""
    query_vector = document_processor.openai_client.create_embeddings(query)
    matches = search_libraries(
        query_vector,
        library_ids,
        top_k=max_context_snippets,
        query_text="",
        include_vector=False,
    )
    chunks = [
        RetrievedChunk(
            text=match["text"],
            source_ref=match["source_ref"],
            score=match["score"],
            chunk_index=match.get("chunk_index", 0),
            source_type="library",
            library=match.get("library"),
        )
        for match in matches
    ]

    def _persist(tag, chunk) -> None:
        if target:
            target.save_library_snippet(tag, chunk)

    return ContextAssembler().assemble(
        chunks,
        on_keep=_persist,
        citations=target.citations if target is not None else None,
    )


async def _search_libraries_for_query(
    document_processor: DocumentProcessor,
    query: str,
    library_ids: List[int],
    payer_user_id: Optional[int],
    payer_bot_id: Optional[int],
    max_context_snippets: int,
    rag_mode: str,
    target: Optional[Any],
    failures: Optional[List[str]] = None,
) -> List[str]:
    """Async wrapper — library search touches the ORM and opens vector clients.

    Failures are collected rather than raised; see
    ``_search_documents_for_query``.
    """
    try:
        if rag_mode == RagMode.NAIVE:
            return await sync_to_async(_run_naive_library_search)(
                document_processor,
                query,
                library_ids,
                max_context_snippets,
                target,
            )
        return await sync_to_async(run_library_search)(
            document_processor,
            query,
            library_ids,
            payer_user_id,
            payer_bot_id,
            max_context_snippets,
            target,
        )
    except Exception as exc:
        logger.warning("Library context retrieval failed: %s", exc)
        if failures is not None:
            failures.append(f"libraries: {exc}")
        return []
