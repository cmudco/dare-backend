"""Format ranked chunks as cited, size-bounded model context."""

from dataclasses import replace
from typing import Callable, Dict, List, Optional, Tuple

from core.services.rag.config import setting
from core.services.rag.dtos import CitationLedger, Grounding, RetrievedChunk

DEFAULT_CHAR_BUDGET = 16000
DEFAULT_SNIPPET_CAP = 2000
GROUNDING_PREFIX = "[grounding]"


class ContextAssembler:
    """Ranked chunks (+ grounding) -> ordered, [S#]-cited, budget-bounded blocks."""

    def assemble(
        self,
        chunks: List[RetrievedChunk],
        grounding: Optional[Grounding] = None,
        on_keep: Optional[Callable[[int, RetrievedChunk], None]] = None,
        citations: Optional[CitationLedger] = None,
    ) -> List[str]:
        budget = int(setting("RAG_CONTEXT_CHAR_BUDGET", DEFAULT_CHAR_BUDGET))
        cap = int(setting("RAG_SNIPPET_CHAR_CAP", DEFAULT_SNIPPET_CAP))
        ledger = citations if citations is not None else CitationLedger()

        kept: List[RetrievedChunk] = []
        used = 0
        for chunk in chunks:
            if len(chunk.text) > cap:
                chunk = replace(chunk, text=chunk.text[:cap].rstrip() + " …")
            size = len(self._format(0, chunk, {}, ledger))
            if used + size > budget and kept:
                break  # stay within the prompt budget
            used += size
            kept.append(chunk)

        numbers = [
            ledger.tag(chunk.citation_source, chunk.chunk_index) for chunk in kept
        ]
        # A hop cites its source only when that passage is in this context.
        tags = {(c.file_id, c.chunk_index): n for c, n in zip(kept, numbers)}
        blocks = self.grounding_blocks(grounding)
        for chunk, number in zip(kept, numbers):
            blocks.append(self._format(number, chunk, tags, ledger))
            if on_keep is not None:
                on_keep(number, chunk)
        return blocks

    @staticmethod
    def grounding_blocks(grounding: Optional[Grounding]) -> List[str]:
        if grounding is None or grounding.answer_found:
            return []
        return [
            f"{GROUNDING_PREFIX} Retrieval confidence is low "
            f"(top score {grounding.top_score:.2f}). If the passages below do "
            "not answer the question, say it is not in the sources."
        ]

    def _format(
        self,
        n: int,
        chunk: RetrievedChunk,
        tags: Dict[Tuple[str, int], int],
        ledger: CitationLedger,
    ) -> str:
        cap = int(setting("RAG_SNIPPET_CHAR_CAP", DEFAULT_SNIPPET_CAP))
        text = chunk.text
        if len(text) > cap:
            text = text[:cap].rstrip() + " …"
        if chunk.source_type == "library" and chunk.library is not None:
            header = f"{ledger.label(n)}{chunk.library.name} - {chunk.source_ref} (shared library)"
        else:
            name = chunk.source_ref or chunk.file_name or "document"
            header = f"{ledger.label(n)}{name}" + "".join(
                f" · {part}" for part in self._location(chunk)
            )
            if chunk.via is not None:
                source_file = chunk.via.source_file_id or chunk.file_id
                source_tag = tags.get((source_file, chunk.via.source_chunk_index))
                if chunk.via.kind == "walk":
                    # A walk that starts at an entity named in the question has
                    # no source chunk to cite.
                    header += self._walk_header(
                        chunk.via, source_tag if chunk.via.source_file_id else None
                    )
                elif chunk.via.kind == "entity":
                    # An entity hop's source chunk may live in a file that
                    # was not cited (e.g. it fell out of budget); "chunk 38"
                    # from another document is not a usable pointer, so drop
                    # the origin instead of naming a chunk the model can't see.
                    if source_tag is not None:
                        header += (
                            f' · shares "{chunk.via.raw_text}" with [S{source_tag}]'
                        )
                    else:
                        header += f' · shares "{chunk.via.raw_text}"'
                else:
                    origin = (
                        f"[S{source_tag}]"
                        if source_tag is not None
                        else f"chunk {chunk.via.source_chunk_index}"
                    )
                    header += f' · followed "{chunk.via.raw_text}" from {origin}'
        return f"{header}:\n{text}"

    @staticmethod
    def _walk_header(via, source_tag: Optional[int]) -> str:
        parts = []
        for step in via.path:
            if step.kind != "entity":
                continue
            parts.append(
                f"{step.label} ({step.relation.replace('_', ' ')})"
                if step.relation
                else step.label
            )
        linked = " -> ".join(parts)
        origin = f" from [S{source_tag}]" if source_tag is not None else ""
        return f' · linked through "{linked}"{origin}' if linked else ""

    @staticmethod
    def _location(chunk: RetrievedChunk) -> List[str]:
        parts: List[str] = []
        if chunk.page_start is not None:
            if chunk.page_end is None or chunk.page_end == chunk.page_start:
                parts.append(f"p. {chunk.page_start}")
            else:
                parts.append(f"pp. {chunk.page_start}–{chunk.page_end}")
        if chunk.section:
            parts.append(chunk.section)
        return parts
