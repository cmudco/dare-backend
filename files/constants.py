from django.db import models

APP_NAME = "files"

MAX_UPLOAD_SIZE_MB = 100
MAX_UPLOAD_SIZE = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# The files DARE accepts, owned here and mirrored by dare-frontend
# src/utils/constants/file.ts. A document type belongs here only if a reader
# extracts its text (file_readers, Docling or the notebook parser).
DOCUMENT_EXTENSIONS = frozenset(
    {"pdf", "docx", "pptx", "txt", "md", "markdown", "csv", "json"}
    | {"xls", "xlsx", "ipynb"}
)
IMAGE_EXTENSIONS = frozenset(
    {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff"}
)
VIDEO_EXTENSIONS = frozenset({"mp4", "webm", "mov", "avi", "mpeg", "ogg"})
AUDIO_EXTENSIONS = frozenset({"mp3", "wav", "m4a", "flac", "aac", "wma", "opus"})
ALLOWED_EXTENSIONS = (
    DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
)

# The same files by MIME subtype, for a file that arrives without a name.
ALLOWED_MIME_SUBTYPES = frozenset(
    {
        "pdf",
        "vnd.openxmlformats-officedocument.wordprocessingml.document",
        "vnd.openxmlformats-officedocument.presentationml.presentation",
        "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "vnd.ms-excel",
        "plain",
        "markdown",
        "x-markdown",
        "csv",
        "json",
        "x-ipynb+json",
        "jpeg",
        "png",
        "gif",
        "webp",
        "bmp",
        "tiff",
        "mp4",
        "webm",
        "quicktime",
        "x-msvideo",
        "mpeg",
        "ogg",
        "wav",
        "x-wav",
        "x-m4a",
        "flac",
        "aac",
        "x-ms-wma",
        "opus",
    }
)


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
    QUEUED = "queued", "Waiting in line"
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
