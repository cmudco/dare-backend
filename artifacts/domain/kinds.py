"""What follows from an artifact's kind."""

import re
from dataclasses import dataclass

from artifacts.constants import ArtifactKind

_WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_POWERPOINT = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
)

# Spaces, control characters and what Windows forbids. Every script keeps its letters.
_NOT_IN_FILE_NAMES = re.compile(r'[\s_\x00-\x1f\x7f-\x9f/\\:*?"<>|]+')
_LONGEST_STEM = 80


@dataclass(frozen=True)
class KindTraits:
    """The file is the content itself or, for Word and PowerPoint, made from it."""

    extension: str
    mime_type: str
    # False: too large for lists and events, which carry null instead of the content.
    in_lists: bool = True
    # The browser runs it in the locked frame and reports whether that worked.
    is_run: bool = False


KINDS = {
    ArtifactKind.VISUAL: KindTraits("js", "text/javascript", is_run=True),
    ArtifactKind.PAGE: KindTraits("html", "text/html", is_run=True),
    ArtifactKind.SLIDES: KindTraits("pptx", _POWERPOINT, is_run=True),
    ArtifactKind.DOCUMENT: KindTraits("docx", _WORD, is_run=True),
    ArtifactKind.MARKDOWN: KindTraits("md", "text/markdown"),
    ArtifactKind.CODE: KindTraits("txt", "text/plain"),
    ArtifactKind.DIAGRAM: KindTraits("mmd", "text/mermaid"),
    ArtifactKind.CHART: KindTraits("json", "application/json"),
    ArtifactKind.REACT: KindTraits("jsx", "text/jsx"),
    ArtifactKind.DOCX: KindTraits("docx", _WORD),
    ArtifactKind.PPTX: KindTraits("pptx", _POWERPOINT),
    ArtifactKind.PDF: KindTraits("pdf", "application/pdf", in_lists=False),
    ArtifactKind.HTML: KindTraits("html", "text/html"),
    ArtifactKind.SVG: KindTraits("svg", "image/svg+xml"),
}


def file_name(title: str, kind: str) -> str:
    """``Park Visits: 2024`` as PowerPoint is ``park_visits_2024.pptx``."""
    stem = _NOT_IN_FILE_NAMES.sub("_", title.lower())[:_LONGEST_STEM].strip("_.")
    return f"{stem or 'artifact'}.{KINDS[kind].extension}"
