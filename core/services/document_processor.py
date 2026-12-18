import logging
import time
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple, Union
from uuid import uuid4

from channels.db import database_sync_to_async
from django.db import DatabaseError, transaction
from django.utils import timezone

from conversations.models import Snippet
from core.config.processing import (
    BATCH_SIZE,
    CHUNK_SIZE,
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    OVERLAP_SIZE,
)
from core.config.vector_db import get_user_namespace
from core.helpers.embeddings import EmbeddingClient
from core.services.document_enrichment_service import DocumentEnrichmentService
from core.services.document_parsers.pdf_outline import extract_pdf_outline
from core.services.document_parsing_service import DocumentParsingService
from core.services.document_text_sanitizer import sanitize_document_text
from core.services.dtos.parsed_document_dto import ParsedDocument, text_only_document
from core.services.embedding_service import EmbeddingService
from core.services.file_processing_journey import FileProcessingJourney
from core.services.file_processor import FileProcessor
from core.services.ingestion_lifecycle import (
    IngestionCancelled,
    ensure_ingestion_owner,
    locked_ingestion_file,
    persist_ingestion_file,
)
from core.services.rag.dtos import CitationLedger, citation_source
from core.services.rag.entity_extractor import EntityMention, extract_entities
from core.services.rag.reference_resolver import ResolvedReference, build_references
from core.services.rag.structured_chunker import (
    CHUNK_FLAT,
    CHUNK_RECOVERED,
    StructuredChunk,
    StructuredChunker,
)
from core.services.table_card import build_table_index, is_table_file
from core.services.vector_integrity import (
    VectorIntegrityError,
    validate_generated,
    verify_stored,
)
from core.services.vector_service import get_vector_service
from files.constants import DocumentProcessingMode
from files.models import File, VectorIndexAttempt
from files.services.document_map_service import DocumentMapService
from knowledge_graph.services.ingest_hook import sync_clusters_after_ingest
from workflows.models import WorkflowStepSnippet

logger = logging.getLogger(__name__)


@dataclass
class PreparedDocumentMap:
    """Unpublished map data prepared without holding the File row lock."""

    chunks: List[Tuple[int, StructuredChunk]] = field(default_factory=list)
    references: List[ResolvedReference] = field(default_factory=list)
    mentions: List[List[EntityMention]] = field(default_factory=list)
    details: Dict = field(default_factory=dict)


class DocumentProcessor:
    def __init__(
        self,
        openai_client=None,
        vector_service=None,
        embedding_service=None,
        file_processor=None,
        user_id=None,
        parsing_service=None,
        enrichment_service=None,
    ):
        self.openai_client = openai_client or EmbeddingClient()
        self.user_id = user_id
        self.vector_service = vector_service
        self.embedding_service = embedding_service or EmbeddingService(
            self.openai_client
        )
        self.parsing_service = parsing_service or DocumentParsingService()
        self.enrichment_service = enrichment_service or DocumentEnrichmentService()
        self.file_processor = file_processor or FileProcessor(self.parsing_service)

    def _ensure_vector_service(self):
        """Ensure we have a vector service available, initializing it if needed."""
        if self.vector_service is None:
            self.vector_service = get_vector_service(self.user_id)

    def update_vector_service(self, user_id, *, backend=None):
        """Update the vector service if the user has changed."""
        if user_id and (self.vector_service is None or self.user_id != user_id):
            if self.vector_service is not None:
                self.vector_service.close()
            self.user_id = user_id
            self.vector_service = get_vector_service(user_id, backend=backend)

    def create_file_embeddings(
        self,
        file: File,
        chunk_size=None,
        overlap_size=None,
        journey: Optional[FileProcessingJourney] = None,
        parsed: Optional[ParsedDocument] = None,
        ocr_page_limit: Optional[int] = None,
        continue_existing_enrichment: bool = False,
        retry_failed_images: bool = False,
        require_vectors: bool = False,
        model_identifier: str = "",
    ) -> int:
        """Process a single file and create embeddings.

        Returns the number of vectors stored. Zero is a legitimate outcome for
        a file that carries no text — an image-only PDF — and the caller is
        responsible for reporting that honestly rather than as success.
        """
        staging_key = None
        self.index_attempt = None
        published = False
        owns_journey = journey is None
        journey = journey or FileProcessingJourney(file)
        if owns_journey:
            journey.begin_attempt()

        try:
            user_chunk_size = getattr(file.user, "chunk_size", CHUNK_SIZE)
            user_overlap_size = getattr(file.user, "overlap_size", OVERLAP_SIZE)

            try:
                if chunk_size is not None and not isinstance(chunk_size, int):
                    chunk_size = int(chunk_size)
            except (ValueError, TypeError):
                chunk_size = None
            try:
                if overlap_size is not None and not isinstance(overlap_size, int):
                    overlap_size = int(overlap_size)
            except (ValueError, TypeError):
                overlap_size = None

            effective_chunk_size = (
                chunk_size if chunk_size is not None else user_chunk_size
            )
            effective_overlap_size = (
                overlap_size if overlap_size is not None else user_overlap_size
            )

            if parsed is None:
                with journey.stage("parsing") as stage:
                    parsed = self.parse_file(file)
                    self._record_parse_details(stage, parsed)

            with journey.stage("enriching") as stage:
                enrichment = self.enrichment_service.enrich(
                    file,
                    parsed,
                    page_limit=ocr_page_limit,
                    continue_existing=continue_existing_enrichment,
                    **({"retry_failed_images": True} if retry_failed_images else {}),
                    **(
                        {"model_identifier": model_identifier}
                        if model_identifier
                        else {}
                    ),
                )
                content = enrichment.text
                summary = enrichment.document_model.get("enrichment", {})
                details = {
                    "outcome": summary.get("status", "not_needed"),
                    "model": summary.get("model"),
                    "visual_operations": enrichment.attempted_calls,
                    "provider_requests": enrichment.provider_requests,
                    "cache_hits": enrichment.cache_hits,
                    "described_figures": enrichment.described_figures,
                    "transcribed_pages": enrichment.transcribed_pages,
                    "processed_pages": enrichment.processed_pages,
                    "blank_pages": enrichment.blank_pages,
                    "detected_textless_pages": summary.get("detected_textless_pages"),
                    "selected_textless_pages": summary.get("selected_textless_pages"),
                    "deferred_textless_pages": summary.get("deferred_textless_pages"),
                    "failed_calls": enrichment.failed_calls,
                }
                if summary.get("status") == "not_needed":
                    stage.skip("No visual content required enrichment.", **details)
                elif summary.get("status") in {"partial", "unavailable"}:
                    stage.partial(
                        summary.get("reason")
                        or "Some visual content could not be enriched.",
                        **details,
                    )
                else:
                    stage.add_details(**details)

            generation = uuid4().hex
            with locked_ingestion_file(file):
                VectorIndexAttempt.objects.filter(file=file, status="running").update(
                    status="abandoned",
                    finished_at=timezone.now(),
                    error="A newer attempt started before this one finished.",
                )
                self.index_attempt = VectorIndexAttempt.objects.create(
                    file=file,
                    generation=generation,
                    owner_id=file.user_id,
                    backend=file.user.vector_db,
                )
            with journey.stage("embedding") as stage:
                index_parsed, index_model, index_content = (
                    parsed,
                    enrichment.document_model,
                    content,
                )
                file_name = file.name or file.file.name
                if is_table_file(file_name):
                    # The full table stays in extracted_text for full-file
                    # reading and the Code sandbox; search gets the summary
                    # card plus any free-text answers.
                    with file.file.open("rb") as handle:
                        table = build_table_index(handle.read(), file_name)
                    index_parsed = text_only_document(table.text, parser="basic")
                    index_model, index_content = index_parsed.to_dict(), table.text
                    stage.add_details(
                        indexed_as=(
                            "table summary and text answers"
                            if table.text_columns
                            else "table summary"
                        ),
                        text_columns=list(table.text_columns),
                        text_rows=table.rows_with_text,
                        indexed_text_rows=table.indexed_rows,
                    )
                    if table.capped:
                        stage.partial(
                            f"Text answers were indexed for {table.indexed_rows:,} of "
                            f"{table.rows_with_text:,} rows, the per-file limit. "
                            "The Code sandbox still reads every row."
                        )
                vectors, prepared_map = self._embed_with_structure(
                    file,
                    index_parsed,
                    index_model,
                    index_content,
                    effective_chunk_size,
                    effective_overlap_size,
                )
                if require_vectors and not vectors:
                    raise RuntimeError(
                        "No searchable text was produced; the previous index was retained."
                    )
                stage.add_details(
                    text_characters=len(index_content),
                    chunks=len(vectors),
                    chunk_size=effective_chunk_size,
                    overlap_size=effective_overlap_size,
                    **prepared_map.details,
                )

            with journey.stage("indexing") as stage:
                ensure_ingestion_owner(file)
                self.update_vector_service(
                    file.user.id, backend=self.index_attempt.backend
                )
                if vectors:
                    staging_key = generation
                    confirmed_vectors = self._store_vectors(
                        vectors, file.user.id, staging_key
                    )
                    stage.add_details(
                        attempted_vectors=len(vectors),
                        acknowledged_vectors=confirmed_vectors,
                        expected_vectors=self.index_attempt.expected_count,
                        generated_vectors=self.index_attempt.generated_count,
                        verified_vectors=self.index_attempt.verified_count,
                        verified_at=self.index_attempt.verified_at,
                        verification_seconds=self.index_attempt.verification_seconds,
                        generation=generation,
                    )
                # The map and generation pointer change together, only after
                # external writes are verified and this attempt still owns the file.
                with locked_ingestion_file(file) as current:
                    previous_key = current.vector_index_key
                    previous_backend = current.vector_db_source
                    if vectors:
                        DocumentMapService.replace(
                            file, prepared_map.chunks, prepared_map.references
                        )
                        DocumentMapService.replace_entities(
                            file, prepared_map.chunks, prepared_map.mentions
                        )
                        DocumentMapService.write_chunk_indexes(
                            file, prepared_map.chunks
                        )
                        file.index_generation = generation
                        file.vector_db_source = self.index_attempt.backend
                        persist_ingestion_file(
                            file, ["index_generation", "vector_db_source"]
                        )
                    self.index_attempt.status = "published" if vectors else "empty"
                    self.index_attempt.save()
                published = bool(vectors)
                stage.add_details(
                    backend=type(self.vector_service).__name__.removesuffix(
                        "VectorService"
                    ),
                    vectors=len(vectors),
                )
            if vectors:
                transaction.on_commit(
                    lambda: self._retire_generation(
                        file, previous_key, file.user.id, previous_backend
                    )
                )
                transaction.on_commit(lambda: sync_clusters_after_ingest(file.user_id))

            if owns_journey:
                journey.complete_attempt()
            return len(vectors)
        except Exception as error:
            # Cleanup must still run if deletion has cascaded the attempt row.
            if staging_key and not published and self.vector_service is not None:
                try:
                    self.vector_service.delete_file_vectors(staging_key, file.user.id)
                except Exception:
                    logger.warning(
                        "Could not clean staged document index %s",
                        staging_key,
                        exc_info=True,
                    )
            cancelled = isinstance(error, IngestionCancelled)
            if not cancelled and not isinstance(error, DatabaseError):
                try:
                    ensure_ingestion_owner(file)
                except IngestionCancelled:
                    cancelled = True
            if self.index_attempt is not None:
                attempt = self.index_attempt
                attempt.status = (
                    "published"
                    if published
                    else ("abandoned" if cancelled else "failed")
                )
                attempt.finished_at = None if published else timezone.now()
                attempt.error = (
                    "File removed or ingestion attempt replaced"
                    if cancelled
                    else (
                        f"{type(error).__name__}: {str(error)}"[:2000]
                        if isinstance(error, VectorIntegrityError)
                        else f"{type(error).__name__}: Index creation failed; see correlated worker logs."
                    )
                )
                try:
                    VectorIndexAttempt.objects.filter(
                        pk=attempt.pk, status="running"
                    ).update(
                        **{
                            field.name: getattr(attempt, field.name)
                            for field in attempt._meta.concrete_fields
                            if field.name not in {"id", "file", "created_at"}
                        }
                    )
                except DatabaseError:
                    logger.exception(
                        "Could not record index attempt failure for file %s", file.pk
                    )
            if cancelled:
                raise IngestionCancelled(
                    "File removed or ingestion attempt replaced"
                ) from error
            if owns_journey:
                journey.fail_attempt(error)
            raise RuntimeError(
                f"Error processing file: {sanitize_document_text(str(error))}"
            ) from error
        finally:
            if self.vector_service is not None:
                self.vector_service.close()
                self.vector_service = None

    def parse_file(self, file: File) -> ParsedDocument:
        """Parse a file and persist its text and document model.

        Exposed on the processor so the ingestion task can inspect the parse —
        page count, pages without text — and decide the file's status without
        parsing the document a second time.
        """
        return self.parsing_service.parse_and_persist(file)

    @staticmethod
    def _record_parse_details(stage, parsed: ParsedDocument) -> None:
        classified_pictures = sum(
            1
            for element in parsed.elements
            if element.kind == "picture" and element.classifications
        )
        stage.add_details(
            parser=parsed.parser,
            fallback_from=parsed.fallback_from,
            fallback_reason=parsed.fallback_reason,
            pages=parsed.structure.pages,
            elements=len(parsed.elements),
            sections=parsed.structure.sections,
            tables=parsed.structure.tables,
            pictures=parsed.structure.pictures,
            classified_pictures=classified_pictures,
            parser_reported_seconds=round(parsed.duration_seconds, 3),
        )

    def create_user_files_embeddings(self, user_id: int) -> bool:
        """Process all files belonging to a specific user"""
        try:
            files = File.active_objects.filter(
                user_id=user_id, is_deleted=False, is_active=True
            )
            if not files:
                return True

            for file in files:
                try:
                    self.create_file_embeddings(file)
                except Exception as e:
                    continue

            return True

        except Exception as e:
            raise Exception(f"Error processing user files: {str(e)}")

    def _embed_with_structure(
        self,
        file: File,
        parsed: ParsedDocument,
        document_model: Dict,
        content: str,
        chunk_size: int,
        overlap_size: int,
    ) -> Tuple[List[Tuple[str, List[float], Dict]], PreparedDocumentMap]:
        """Chunk, embed and prepare the map without publishing any rows.

        Publication persists the map only after the vectors have been verified.
        """
        # Basic parses carry no elements, so the chunker's flat path applies:
        # LangChain's recursive splitter cutting on paragraph, line and
        # sentence boundaries with the configured overlap.
        basic = (
            file.processing_mode == DocumentProcessingMode.BASIC
            or parsed.parser == "basic"
        )
        chunker = StructuredChunker(chunk_size, overlap_size)
        fallback_text = "\n\n".join(
            part
            for part in (content, parsed.embeddable_text, parsed.recovery_text)
            if part and part.strip()
        )
        structured = chunker.chunk(parsed, document_model, fallback_text=fallback_text)
        minimum_retrieval_chars = chunker.minimum_text_size
        attempt = getattr(self, "index_attempt", None)
        if attempt is not None:
            attempt.expected_count = len(structured)
        try:
            vectors = self.embedding_service.create_embeddings_with_metadata(
                [chunk.searchable_text for chunk in structured],
                file.id,
                file.user.id,
                file.name or file.file.name,
                file.file_type,
            )
        except Exception as error:
            if attempt is not None:
                attempt.generated_count = getattr(error, "generated_count", 0)
            raise
        if attempt is not None:
            attempt.generated_count = len(vectors)
        validate_generated(
            vectors,
            [chunk.searchable_text for chunk in structured],
            file.id,
            file.user.id,
        )
        if any(
            metadata.get("file_name") != (file.name or file.file.name)
            or metadata.get("file_type") != file.file_type
            for _, _, metadata in vectors
        ):
            raise VectorIntegrityError("Embedding file metadata does not match")
        if not vectors:
            return [], PreparedDocumentMap(
                details={
                    "structured": False,
                    "chunk_rows": 0,
                    "references_found": 0,
                    "references_resolved": 0,
                    "entities_found": 0,
                    "entity_lanes": [],
                    "entities_error": False,
                    "recovered_chunks": 0,
                    "recovered_characters": 0,
                    "contextualized_chunks": 0,
                }
            )

        vectors = self._attach_source_text(vectors, structured)
        indexed = self._align_chunks(structured, vectors)
        recovered = [
            (index, chunk)
            for index, chunk in indexed
            if chunk.element_kind == CHUNK_RECOVERED
        ]
        mapped = [
            (index, chunk)
            for index, chunk in indexed
            if chunk.element_kind != CHUNK_RECOVERED
        ]
        is_structured = bool(mapped) and mapped[0][1].element_kind != CHUNK_FLAT
        references = []
        if is_structured:
            try:
                positional = build_references(
                    parsed.elements,
                    [chunk for _, chunk in mapped],
                    extract_pdf_outline(file),
                )
                index_of = [index for index, _ in mapped]
                references = [
                    replace(
                        reference,
                        source_chunk_index=index_of[reference.source_chunk_index],
                        target_chunk_index=(
                            index_of[reference.target_chunk_index]
                            if reference.target_chunk_index is not None
                            else None
                        ),
                    )
                    for reference in positional
                ]
            except Exception as error:
                logger.warning(
                    "Reference extraction failed for file %s: %s",
                    file.id,
                    error,
                    exc_info=True,
                )
        found = len(references)
        resolved = sum(
            reference.target_chunk_index is not None for reference in references
        )

        entities_found, entity_lanes, entities_error = 0, ["identifiers"], False
        mentions = []
        try:
            mentions, entity_lanes = extract_entities(
                [chunk.text for _, chunk in mapped]
            )
            entities_found = sum(
                len({(mention.kind, mention.key) for mention in group})
                for group in mentions
            )
        except Exception as error:
            entities_error = True
            logger.warning(
                "Entity extraction failed for file %s: %s",
                file.id,
                error,
                exc_info=True,
            )

        return vectors, PreparedDocumentMap(
            chunks=mapped,
            references=references,
            mentions=mentions,
            details={
                "structured": is_structured,
                "minimum_retrieval_chars": minimum_retrieval_chars,
                "chunking_strategy": (
                    "Text boundaries" if basic else "Document structure"
                ),
                "contextualized_chunks": sum(
                    bool(chunk.retrieval_text) for _, chunk in mapped
                ),
                "recovered_chunks": len(recovered),
                "recovered_characters": sum(len(chunk.text) for _, chunk in recovered),
                "references_found": found,
                "references_resolved": resolved,
                "chunk_rows": len(mapped),
                "entities_found": entities_found,
                "entity_lanes": entity_lanes,
                "entities_error": entities_error,
            },
        )

    @staticmethod
    def _attach_source_text(
        vectors: List[Tuple[str, List[float], Dict]],
        chunks: List[StructuredChunk],
    ) -> List[Tuple[str, List[float], Dict]]:
        """Keep cited source text separate from the contextual embedding input."""
        enriched = []
        for vector_id, embedding, metadata in vectors:
            try:
                chunk = chunks[int(metadata["chunk_index"])]
            except (IndexError, KeyError, TypeError, ValueError):
                enriched.append((vector_id, embedding, metadata))
                continue
            enriched.append(
                (
                    vector_id,
                    embedding,
                    {**metadata, "body_text": chunk.text},
                )
            )
        return enriched

    @staticmethod
    def _align_chunks(
        chunks: List[StructuredChunk], vectors: List[Tuple[str, List[float], Dict]]
    ) -> List[Tuple[int, StructuredChunk]]:
        """Pair each stored vector with its chunk using the index the embedder assigned."""
        indexed: List[Tuple[int, StructuredChunk]] = []
        for _, _, metadata in vectors:
            try:
                position = int(metadata["chunk_index"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= position < len(chunks):
                indexed.append((position, chunks[position]))
        return indexed

    def _store_vectors(
        self,
        vectors: List[Tuple[str, List[float], Dict]],
        user_id: int,
        file_id: Union[int, str],
    ) -> int:
        """Write an isolated generation; the File row publishes it after success."""
        vectors = [
            (f"{vector_id}:{file_id}", embedding, {**metadata, "file_id": str(file_id)})
            for vector_id, embedding, metadata in vectors
        ]
        attempt = getattr(self, "index_attempt", None)
        for i in range(0, len(vectors), BATCH_SIZE):
            batch = vectors[i : i + BATCH_SIZE]
            if attempt is not None:
                attempt.attempted_count += len(batch)
            try:
                stored = self.vector_service.upsert_vectors(
                    vectors=batch, namespace=get_user_namespace(user_id)
                )
            except Exception as error:
                if attempt is not None:
                    attempt.acknowledged_count += getattr(
                        error, "acknowledged_count", 0
                    )
                raise
            if stored is not True:
                raise RuntimeError("Vector backend rejected the replacement batch")
            if attempt is not None:
                attempt.acknowledged_count += len(batch)
        if vectors:
            started = time.monotonic()
            try:
                logical_id = attempt.file_id if attempt else vectors[0][0].split("_")[1]
                for retry in range(3):
                    objects = self.vector_service.read_generation(
                        file_id, user_id, logical_id
                    )
                    try:
                        verify_stored(vectors, objects)
                        break
                    except ValueError:
                        if retry == 2:
                            raise
                        time.sleep(0.5 * (retry + 1))
                if attempt is not None:
                    attempt.verified_count = len(objects)
                    attempt.verified_at = timezone.now()
            finally:
                if attempt is not None:
                    attempt.verification_seconds = round(time.monotonic() - started, 3)
        return len(vectors)

    @classmethod
    def _retire_generation(cls, file, index_key, user_id, backend):
        """Drop the replaced vectors and close the book on their attempt row."""
        cls._retire_index(index_key, user_id, backend)
        VectorIndexAttempt.objects.filter(
            file=file, generation=index_key, status="published"
        ).update(status="retired", finished_at=timezone.now())

    @staticmethod
    def _retire_index(index_key, user_id, backend):
        service = None
        try:
            service = get_vector_service(user_id, backend=backend)
            service.delete_file_vectors(index_key, user_id)
        except Exception:
            # Retired generations are never searched, even when cleanup is unavailable.
            logger.warning(
                "Could not retire document index %s", index_key, exc_info=True
            )
        finally:
            if service is not None:
                service.close()

    async def _save_snippets(self, snippets_to_save, message_obj):
        """Save retrieved snippets to the database."""
        try:
            successful_saves = 0
            for i, snippet_data in enumerate(snippets_to_save):
                try:
                    file_id = snippet_data["file_id"]
                    file = await database_sync_to_async(File.active_objects.get)(
                        id=file_id
                    )
                    snippet = await database_sync_to_async(
                        Snippet.active_objects.create
                    )(
                        message=message_obj,
                        file=file,
                        text=snippet_data["text"],
                        similarity_score=snippet_data["similarity_score"],
                        chunk_index=snippet_data["chunk_index"],
                        citation_tag=snippet_data["citation_tag"],
                    )
                    successful_saves += 1
                except File.DoesNotExist:
                    continue
                except Exception:
                    continue
        except Exception:
            return

    async def _save_workflow_step_snippets(
        self, snippets_to_save, workflow_run_step_obj
    ):
        """Save retrieved snippets for workflow steps to the database."""
        try:

            successful_saves = 0
            for i, snippet_data in enumerate(snippets_to_save):
                try:
                    file_id = snippet_data["file_id"]
                    file = await database_sync_to_async(File.active_objects.get)(
                        id=file_id
                    )
                    snippet = await database_sync_to_async(
                        WorkflowStepSnippet.active_objects.create
                    )(
                        workflow_run_step=workflow_run_step_obj,
                        file=file,
                        text=snippet_data["text"],
                        similarity_score=snippet_data["similarity_score"],
                        chunk_index=snippet_data["chunk_index"],
                        vector_db_source=snippet_data.get("vector_db_source"),
                    )
                    successful_saves += 1
                except File.DoesNotExist:
                    continue
                except Exception:
                    continue
        except Exception:
            return

    async def search_similar_documents(
        self,
        query_text: str,
        file_ids: List[int],
        user_id: int,
        top_k: int = DEFAULT_TOP_K,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
        message_obj=None,
        workflow_run_step_obj=None,
        failures: Optional[List[str]] = None,
        citations: Optional[CitationLedger] = None,
    ) -> str:
        """Search for similar documents based on the query text.

        A broken vector backend degrades to "no context" rather than failing
        the turn, but the reason is logged and recorded in ``failures`` — an
        unreachable index and a genuinely empty result must not look alike.
        """
        if not file_ids:
            return ""

        try:
            query_embedding = await database_sync_to_async(
                self.openai_client.create_embeddings
            )(query_text)

            results = await database_sync_to_async(self._query_document_vectors)(
                vector=query_embedding,
                user_id=user_id,
                file_ids=file_ids,
                top_k=top_k,
                query_text=query_text,
            )

            return await self._process_search_results(
                results,
                similarity_threshold,
                message_obj,
                workflow_run_step_obj,
                citations,
            )
        except Exception as e:
            logger.warning("Document similarity search failed: %s", e)
            if failures is not None:
                failures.append(f"documents: {e}")
            return ""

    def _query_document_vectors(self, *, user_id: int, **kwargs) -> List[Dict]:
        """Run backend selection and active-generation lookup outside the event loop."""
        self.update_vector_service(user_id)
        return self.vector_service.search_documents(user_id=user_id, **kwargs)

    async def _process_search_results(
        self,
        results: List[Dict],
        similarity_threshold: float,
        message_obj=None,
        workflow_run_step_obj=None,
        citations: Optional[CitationLedger] = None,
    ) -> str:
        """Process search results and collect context."""
        context_parts = []
        snippets_to_save = []
        ledger = citations if citations is not None else CitationLedger()

        for match in results:
            score = match.get("score", 0.0)
            if score < similarity_threshold:
                continue

            metadata = match.get("metadata", {})
            text = metadata.get("body_text") or metadata.get("text", "")
            file_id = metadata.get("file_id", "")
            file_name = metadata.get("file_name", "Unknown file")
            chunk_index = metadata.get("chunk_index", 0)
            vector_db_source = metadata.get("vector_db_source")

            if text:
                # A passage keeps its [S#] tag for the whole conversation.
                number = ledger.tag(citation_source(file_id, None, ""), chunk_index)
                context_parts.append(f"{ledger.label(number)}{file_name}:\n{text}")

                if message_obj:
                    snippets_to_save.append(
                        {
                            "message": message_obj,
                            "file_id": file_id,
                            "text": text,
                            "similarity_score": score,
                            "chunk_index": chunk_index,
                            "citation_tag": number,
                        }
                    )
                elif workflow_run_step_obj:
                    snippets_to_save.append(
                        {
                            "workflow_run_step": workflow_run_step_obj,
                            "file_id": file_id,
                            "text": text,
                            "similarity_score": score,
                            "chunk_index": chunk_index,
                            "vector_db_source": vector_db_source,
                        }
                    )

        if snippets_to_save and message_obj:
            await self._save_snippets(snippets_to_save, message_obj)
        elif snippets_to_save and workflow_run_step_obj:
            await self._save_workflow_step_snippets(
                snippets_to_save, workflow_run_step_obj
            )

        return "\n\n".join(context_parts)

    def delete_file_vectors(self, file_id: int, user_id: int) -> bool:
        """Delete all vectors related to a specific file"""
        try:
            return self.vector_service.delete_file_vectors(file_id, user_id)
        except Exception as e:
            raise Exception(f"Error deleting file vectors: {str(e)}")
