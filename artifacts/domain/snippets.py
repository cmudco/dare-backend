"""Decide how a chat code block becomes an artifact."""

import re
from dataclasses import dataclass

from artifacts.constants import HTML_LANGUAGES, ArtifactKind

# The name a code gives itself, the surest one first.
_NAMES = (
    re.compile(r"export\s+default\s+function\s+([A-Za-z_]\w*)"),
    # A leading `# …` or `// …` line, but not a shebang, preprocessor line, or pragma.
    re.compile(r"\A\s*(?:#(?![!a-z])|//)\s*([^\n]{3,60})"),
    re.compile(r"<title>\s*([^<]{1,80}?)\s*</title>", re.IGNORECASE),
)
_LANGUAGE_LABELS = {
    "html": "HTML",
    "svg": "SVG",
    "css": "CSS",
    "sql": "SQL",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "py": "Python",
    "cpp": "C++",
    "csharp": "C#",
}


@dataclass(frozen=True)
class SnippetArtifactShape:
    kind: str
    title: str
    language: str


def snippet_artifact_shape(language: str, content: str) -> SnippetArtifactShape:
    language = language.strip().lower()
    return SnippetArtifactShape(
        kind=ArtifactKind.HTML if language in HTML_LANGUAGES else ArtifactKind.CODE,
        title=_snippet_title(language, content),
        language=language or "text",
    )


def _snippet_title(language: str, content: str) -> str:
    """The name the code gives itself, falling back to the language."""
    for name in _NAMES:
        if found := name.search(content):
            return found.group(1).strip()
    label = _LANGUAGE_LABELS.get(language, language.capitalize() or "Code")
    return f"{label} snippet"
