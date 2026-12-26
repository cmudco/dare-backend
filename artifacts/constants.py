from django.db import models

APP_NAME = "artifacts"


class ArtifactType(models.TextChoices):
    """Types of artifacts that can be generated."""

    DOCUMENT = "document", "Document"
    CODE = "code", "Code"
    DIAGRAM = "diagram", "Diagram"
    CHART = "chart", "Chart"
    REACT = "react", "React Component"
    DOCX = "docx", "Word Document"
    PPTX = "pptx", "PowerPoint Presentation"
    PDF = "pdf", "PDF Document"
    HTML = "html", "HTML Page"
    SVG = "svg", "SVG Image"


class ArtifactStatus(models.TextChoices):
    """Status of artifact generation."""

    PLANNING = "planning", "Planning"
    GENERATING = "generating", "Generating"
    PAUSED = "paused", "Paused"
    COMPLETED = "completed", "Completed"
    ERROR = "error", "Error"


# Content type mappings for artifacts
ARTIFACT_CONTENT_TYPES = {
    "chart": "application/vnd.dare.chart+json",
    "diagram": "text/mermaid",
    "docx": "application/vnd.dare.docx+json",
    "pptx": "application/vnd.dare.pptx+json",
    "document": "text/markdown",
    "code": "text/plain",
    "react": "application/vnd.dare.react+jsx",
    "pdf": "application/pdf",
    "html": "text/html",
    "svg": "image/svg+xml",
}

# How long a tool waits to hear from the browser whether a new version ran.
REPORT_TIMEOUT_SECONDS = 5

# The code of a page writes its own error messages.
MAX_REPORT_ERROR_CHARS = 500

# source_tool for artifacts a user opens from a chat code block.
SNIPPET_ARTIFACT_SOURCE_TOOL = "code_block"

# Fenced-code language -> (artifact type, file extension).
SNIPPET_ARTIFACT_LANGUAGES = {
    "jsx": (ArtifactType.REACT, "jsx"),
    "tsx": (ArtifactType.REACT, "tsx"),
    "html": (ArtifactType.HTML, "html"),
    "svg": (ArtifactType.SVG, "svg"),
    "mermaid": (ArtifactType.DIAGRAM, "mmd"),
    "python": (ArtifactType.CODE, "py"),
    "py": (ArtifactType.CODE, "py"),
    "javascript": (ArtifactType.CODE, "js"),
    "js": (ArtifactType.CODE, "js"),
    "typescript": (ArtifactType.CODE, "ts"),
    "ts": (ArtifactType.CODE, "ts"),
    "java": (ArtifactType.CODE, "java"),
    "c": (ArtifactType.CODE, "c"),
    "cpp": (ArtifactType.CODE, "cpp"),
    "csharp": (ArtifactType.CODE, "cs"),
    "go": (ArtifactType.CODE, "go"),
    "rust": (ArtifactType.CODE, "rs"),
    "ruby": (ArtifactType.CODE, "rb"),
    "php": (ArtifactType.CODE, "php"),
    "sql": (ArtifactType.CODE, "sql"),
    "css": (ArtifactType.CODE, "css"),
    "bash": (ArtifactType.CODE, "sh"),
    "shell": (ArtifactType.CODE, "sh"),
    "r": (ArtifactType.CODE, "r"),
    "json": (ArtifactType.CODE, "json"),
    "yaml": (ArtifactType.CODE, "yaml"),
}
