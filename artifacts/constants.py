from django.db import models

APP_NAME = "artifacts"


class ArtifactKind(models.TextChoices):
    """What an artifact is: how it is written, shown and downloaded."""

    VISUAL = "visual", "Visual"
    PAGE = "page", "Page"
    SLIDES = "slides", "Slides"
    DOCUMENT = "document", "Document"

    MARKDOWN = "markdown", "Markdown Document"
    CODE = "code", "Code"
    DIAGRAM = "diagram", "Diagram"
    CHART = "chart", "Chart"
    REACT = "react", "React Component"
    DOCX = "docx", "Word Document"
    PPTX = "pptx", "PowerPoint Presentation"
    PDF = "pdf", "PDF Document"
    HTML = "html", "HTML Page"
    SVG = "svg", "SVG Image"


# The tools a model makes things with. A chat has all of them or none.
USE_SKILL = "use_skill"
MAKE = "make"
CHANGE = "change"
ARTIFACT_TOOL_NAMES = frozenset({USE_SKILL, MAKE, CHANGE})
# In the result of ``make`` and ``change``: the id of the version they saved.
SAVED = "artifact_id"

# How long a tool waits to hear from the browser whether a new version ran.
REPORT_TIMEOUT_SECONDS = 5

# The code of a page writes its own error messages.
MAX_REPORT_ERROR_CHARS = 500

# source_tool for artifacts a user opens from a chat code block.
SNIPPET_ARTIFACT_SOURCE_TOOL = "code_block"

# Fenced-code languages that are more than code.
SNIPPET_KINDS = {
    "jsx": ArtifactKind.REACT,
    "tsx": ArtifactKind.REACT,
    "html": ArtifactKind.HTML,
    "svg": ArtifactKind.SVG,
    "mermaid": ArtifactKind.DIAGRAM,
}
