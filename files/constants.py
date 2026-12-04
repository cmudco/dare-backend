from django.db import models

APP_NAME = "files"
ALLOWED_FILES = [
    # Common extensions
    "docx",
    "doc",
    "pdf",
    "txt",
    "md",
    "markdown",
    "x-markdown",
    "json",
    "csv",
    "xls",
    "xlsx",
    "ipynb",
    "x-ipynb+json",
    "pptx",
    "ppt",
    "jpg",
    "jpeg",
    "png",
    "gif",
    "bmp",
    "tif",
    "tiff",
    "webp",
    # Video extensions (no vectorization - media files only)
    "mp4",
    "webm",
    "quicktime",
    "x-msvideo",
    "mpeg",
    "ogg",
    # Audio extensions (no vectorization - media files only)
    "mp3",
    "mpeg",
    "wav",
    "x-wav",
    "x-m4a",
    "flac",
    "aac",
    "x-ms-wma",
    "opus",
    # MIME suffixes
    "plain",
    "rtf",
    "html",
    "xml",
    "vnd.openxmlformats-officedocument.wordprocessingml.document",
    "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "vnd.ms-excel",
    # Full MIME types
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/msword",
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/html",
    "text/xml",
    "text/csv",
]


class FileStatus(models.IntegerChoices):
    PROCESSING = 0, "Processing"
    PROCESSED = 1, "Processed"
    FAILED = 2, "Failed"
    # Parsed without error, but every page is a scanned image so there was no
    # text to embed. Distinct from FAILED (nothing went wrong) and from
    # PROCESSED (the file cannot answer questions yet).
    NEEDS_OCR = 3, "Needs OCR"
    # Saved with flat text for full-file reading and never indexed;
    # reprocessing it builds the search index.
    STORED = 4, "Stored"


class DocumentOcrStatus(models.TextChoices):
    AWAITING_APPROVAL = "awaiting_approval", "Awaiting approval"
    APPROVED = "approved", "Approved"
    PROCESSING = "processing", "Processing"
    COMPLETE = "complete", "Complete"
    PARTIAL = "partial", "Partially complete"
    UNAVAILABLE = "unavailable", "Unavailable"


class FileProcessingStage(models.TextChoices):
    PARSING = "parsing", "Analyzing document"
    ENRICHING = "enriching", "Describing visuals"
    EMBEDDING = "embedding", "Creating embeddings"
    INDEXING = "indexing", "Storing search index"
    COMPLETE = "complete", "Complete"


class ChunkKind(models.TextChoices):
    TEXT = "text", "Text"
    TABLE = "table", "Table"
    FIGURE = "figure", "Figure"
    PAGE_TRANSCRIPTION = "page_transcription", "Page transcription"
    FLAT = "flat", "Flat text"


class ReferenceKind(models.TextChoices):
    SECTION = "section", "Section"
    FIGURE = "figure", "Figure"
    TABLE = "table", "Table"
    CHAPTER = "chapter", "Chapter"
    APPENDIX = "appendix", "Appendix"
    PAGE = "page", "Page"


class DocumentProcessingMode(models.TextChoices):
    BASIC = "basic", "Basic (text only)"
    ADVANCED = "advanced", "Advanced (Docling)"


class DocumentReprocessingAction(models.TextChoices):
    REPARSE = "reparse", "Reprocess document"
    RETRY_IMAGES = "retry_images", "Retry failed image descriptions"
