"""Decide how a chat code block becomes an artifact."""

import re
from dataclasses import dataclass

from artifacts.constants import SNIPPET_KINDS, ArtifactKind

_REACT_IMPORT = re.compile(r"""from\s+['"]react['"]""")
_DEFAULT_EXPORT_NAME = re.compile(r"export\s+default\s+function\s+([A-Za-z_]\w*)")
_HTML_TITLE = re.compile(r"<title>\s*([^<]{1,80}?)\s*</title>", re.IGNORECASE)
# A leading `# …` or `// …` line, but not a shebang, preprocessor line, or pragma.
_LEADING_COMMENT = re.compile(r"\A\s*(?:#(?![!a-z])|//)\s*([^\n]{3,60})")
_SCRIPT_LANGUAGES = {"javascript", "js", "typescript", "ts"}
_LANGUAGE_LABELS = {
    "html": "HTML",
    "mermaid": "Diagram",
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
    kind = SNIPPET_KINDS.get(language, ArtifactKind.CODE)
    # Models often fence React components as plain JavaScript.
    if language in _SCRIPT_LANGUAGES and _REACT_IMPORT.search(content):
        kind = ArtifactKind.REACT

    return SnippetArtifactShape(
        kind=kind,
        title=_snippet_title(kind, language, content),
        language=language or "text",
    )


def _snippet_title(kind: str, language: str, content: str) -> str:
    """The name the code gives itself, falling back to the language."""
    component = _DEFAULT_EXPORT_NAME.search(content)
    if kind == ArtifactKind.REACT and component:
        return component.group(1)
    named = (
        _HTML_TITLE.search(content)
        if kind == ArtifactKind.HTML
        else _LEADING_COMMENT.search(content)
    )
    if named:
        return named.group(1).strip()
    label = _LANGUAGE_LABELS.get(language, language.capitalize() or "Code")
    return f"{label} snippet"
