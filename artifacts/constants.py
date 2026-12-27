from django.db import models

APP_NAME = "artifacts"


class ArtifactKind(models.TextChoices):
    """What an artifact is: how it is written and shown."""

    VISUAL = "visual", "Visual"
    PAGE = "page", "Page"
    SLIDES = "slides", "Slides"
    DOCUMENT = "document", "Document"

    # A code block of a reply that the user opened.
    CODE = "code", "Code"
    HTML = "html", "HTML Page"
    # The file that an MCP tool rendered.
    PDF = "pdf", "PDF Document"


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

# Fenced-code languages that are shown as a page: SVG is valid HTML.
HTML_LANGUAGES = frozenset({"html", "svg"})
