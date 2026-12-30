import base64
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.core.files.base import ContentFile
from django.db import transaction
from django_rq import enqueue

from core.services.image_formats import (
    PDF_MIME_TYPE,
    UnreadableImage,
    is_tiff,
    tiff_to_pdf,
    to_provider_image,
)
from core.storage.constants import StorageBackendChoice
from files.constants import (
    ALLOWED_EXTENSIONS,
    ALLOWED_MIME_SUBTYPES,
    MAX_UPLOAD_SIZE,
    MAX_UPLOAD_SIZE_MB,
    DocumentProcessingMode,
    FileProcessingStage,
    FileStatus,
)
from files.models import File, Folder, Tag
from files.services.file_news import announce_file_results
from files.tasks import process_file_embeddings

logger = logging.getLogger(__name__)


# Media file MIME type prefixes
MEDIA_MIME_TYPES = {
    "image": [
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/tiff",
        "image/svg+xml",
    ],
    "video": [
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "video/x-msvideo",
        "video/mpeg",
        "video/ogg",
    ],
    "audio": [
        "audio/mpeg",
        "audio/wav",
        "audio/x-wav",
        "audio/mp4",
        "audio/x-m4a",
        "audio/flac",
        "audio/aac",
        "audio/x-ms-wma",
        "audio/opus",
        "audio/ogg",
    ],
}


class FileUploadService:
    """
    Service for handling file uploads with validation and background processing.
    """

    @staticmethod
    def detect_media_type(content_type: str) -> tuple[bool, Optional[str]]:
        """
        Detect if file is a media file (image/video/audio) and return its type.

        Args:
            content_type: MIME type of the file

        Returns:
            tuple: (is_media, media_type) where media_type is 'image', 'video', 'audio', or None
        """
        if not content_type:
            return False, None

        for media_type, mime_types in MEDIA_MIME_TYPES.items():
            if content_type in mime_types or any(
                content_type.startswith(mt.split("/")[0] + "/") for mt in mime_types
            ):
                return True, media_type

        return False, "document"

    @staticmethod
    def validate_file(uploaded_file, file_name: str) -> tuple[bool, Optional[str]]:
        """
        Validate uploaded file.

        Args:
            uploaded_file: Django uploaded file object
            file_name: Name of the file

        Returns:
            tuple: (is_valid, error_message)
        """
        return FileUploadService.validate_file_metadata(
            size=uploaded_file.size,
            file_name=file_name,
            content_type=uploaded_file.content_type,
        )

    @staticmethod
    def validate_file_metadata(
        *, size: int | None, file_name: str, content_type: str | None
    ) -> tuple[bool, Optional[str]]:
        """Validate a file by its size, name and MIME type."""
        if not size:
            return False, "Empty file not allowed"
        if size > MAX_UPLOAD_SIZE:
            return False, f"File is larger than {MAX_UPLOAD_SIZE_MB} MB"
        extension = Path(file_name).suffix.lstrip(".").lower()
        if not FileUploadService.is_allowed_type(extension, content_type):
            kind = f".{extension}" if extension else content_type or "Unknown"
            return False, f"{kind} files are not supported"
        return True, None

    @staticmethod
    def is_allowed_type(extension: str, content_type: str | None) -> bool:
        """Judge a file by its extension, or by its MIME type when it has none.

        Browsers disagree on MIME types for the same extension (.md arrives as
        text/markdown, text/x-markdown, or application/octet-stream), so an
        extension always decides, and an unsupported one is never let in by
        its MIME type.
        """
        if extension:
            return extension in ALLOWED_EXTENSIONS
        return (
            bool(content_type) and content_type.split("/")[-1] in ALLOWED_MIME_SUBTYPES
        )

    @staticmethod
    def create_file_record(
        *,
        user,
        name: str | None,
        size: int | None,
        file_type: str | None,
        storage_backend: int,
        is_valid: bool,
        is_media: bool,
        media_type: str | None,
        error_message: str | None = None,
        index: bool = True,
        tell_owner: bool = False,
    ) -> File:
        """Create a File row from computed metadata/status flags."""
        if not is_valid:
            file_status = FileStatus.FAILED
        elif is_media:
            file_status = FileStatus.PROCESSED
        else:
            file_status = FileStatus.PROCESSING if index else FileStatus.STORED
        return File.active_objects.create(
            user=user,
            name=name,
            size=size,
            file_type=file_type,
            storage_backend=storage_backend,
            status=file_status,
            processing_stage=(
                FileProcessingStage.QUEUED
                if file_status == FileStatus.PROCESSING
                else FileProcessingStage.COMPLETE
            ),
            vector_db_source=user.vector_db if (is_valid and not is_media) else None,
            is_media=is_media,
            media_type=media_type,
            error_message=error_message,
            owner_awaits_result=tell_owner
            and file_status in (FileStatus.PROCESSING, FileStatus.FAILED),
        )

    @staticmethod
    def create_file_instance(
        uploaded_file,
        file_name: str,
        user,
        tag_ids: List[int] = None,
        *,
        chunk_size: int | None = None,
        overlap_size: int | None = None,
        processing_mode: str = DocumentProcessingMode.ADVANCED,
        index: bool = True,
        tell_owner: bool = False,
    ) -> File:
        """
        Create a file instance in the database.

        Args:
            uploaded_file: Django uploaded file object
            file_name: Name of the file
            user: User instance
            tag_ids: List of tag IDs to associate with the file

        Returns:
            File instance
        """
        is_valid, error_message = FileUploadService.validate_file(
            uploaded_file, file_name
        )
        content_type = uploaded_file.content_type
        if is_valid and is_tiff(file_name, content_type):
            uploaded_file, file_name, error_message = FileUploadService._tiff_as_pdf(
                uploaded_file, file_name
            )
            is_valid = error_message is None
            content_type = PDF_MIME_TYPE

        # Detect if this is a media file (image/video)
        is_media, media_type = FileUploadService.detect_media_type(content_type)

        # Get storage backend based on user preference
        storage_backend = getattr(user, "storage_backend", StorageBackendChoice.LOCAL)

        # Create File instance (without saving uploaded bytes yet)
        file_instance = FileUploadService.create_file_record(
            user=user,
            name=file_name,
            size=uploaded_file.size,
            file_type=content_type,
            storage_backend=storage_backend,
            is_valid=is_valid,
            is_media=is_media,
            media_type=media_type,
            error_message=error_message,
            index=index,
            tell_owner=tell_owner,
        )

        file_instance.processing_mode = processing_mode
        file_instance.file.save(file_name, uploaded_file, save=False)
        file_instance.save()

        if tag_ids:
            tags = Tag.objects.filter(id__in=tag_ids)
            file_instance.tags.add(*tags)

        # Only queue background processing job for non-media files (documents)
        if is_valid and not is_media and index:
            # Uploads are batched in one transaction; a job enqueued before it
            # commits can run against a row the worker cannot see yet.
            transaction.on_commit(
                lambda: FileUploadService.enqueue_processing(
                    file_instance, chunk_size, overlap_size
                )
            )
        elif is_media:
            logger.info(
                f"Media file '{file_name}' ({media_type}) uploaded successfully - skipping vectorization"
            )

        return file_instance

    @staticmethod
    def _tiff_as_pdf(uploaded_file, file_name: str):
        """A TIFF upload as a PDF document: (file, name, error or None)."""
        pdf_name = f"{Path(file_name).stem}.pdf"
        try:
            pdf = tiff_to_pdf(uploaded_file.read())
        except UnreadableImage:
            logger.warning(f"Unreadable TIFF upload '{file_name}'")
            return uploaded_file, file_name, "This TIFF image could not be read."
        return ContentFile(pdf, name=pdf_name), pdf_name, None

    @staticmethod
    def enqueue_processing(
        file_instance: File,
        chunk_size: int | None = None,
        overlap_size: int | None = None,
    ) -> None:
        try:
            job = enqueue(
                process_file_embeddings, file_instance.id, chunk_size, overlap_size
            )
        except Exception as e:
            file_instance.status = FileStatus.FAILED
            file_instance.error_message = f"Could not queue processing: {e}"
            file_instance.save(update_fields=["status", "error_message"])
            logger.error(f"Error queueing file '{file_instance.name}': {str(e)}")
            announce_file_results(file_instance.user_id)
            return
        file_instance.job_id = job.id
        file_instance.save(update_fields=["job_id"])
        logger.info(f"Queued document processing for file '{file_instance.name}'")

    @staticmethod
    def upload_files(
        uploaded_files: List,
        file_names: List[str],
        user,
        tag_ids: List[int] = None,
        *,
        chunk_size: int | None = None,
        overlap_size: int | None = None,
        processing_mode: str = DocumentProcessingMode.ADVANCED,
        index: bool = True,
        folder: Folder | None = None,
        tell_owner: bool = False,
    ) -> List[File]:
        """
        Upload multiple files and create file instances.

        Args:
            uploaded_files: List of Django uploaded file objects
            file_names: List of file names
            user: User instance
            tag_ids: List of tag IDs to associate with files
            folder: The user's folder to add the files to, in the same transaction
            tell_owner: The user added these in DARE and will hear how they turn out

        Returns:
            List of File instances
        """
        if len(uploaded_files) != len(file_names):
            raise ValueError("Number of files and names do not match")

        file_instances = []

        with transaction.atomic():
            for idx, uploaded_file in enumerate(uploaded_files):
                file_name = file_names[idx]
                try:
                    file_instance = FileUploadService.create_file_instance(
                        uploaded_file,
                        file_name,
                        user,
                        tag_ids,
                        chunk_size=chunk_size,
                        overlap_size=overlap_size,
                        processing_mode=processing_mode,
                        index=index,
                        tell_owner=tell_owner,
                    )
                    file_instances.append(file_instance)
                except Exception as e:
                    logger.error(f"Failed to upload file {file_name}: {str(e)}")
                    raise
            if folder is not None:
                folder.files.add(*file_instances)
            # No job will report files that were refused.
            transaction.on_commit(lambda: announce_file_results(user.pk))

        return file_instances

    @staticmethod
    def upload_folder_with_files(
        folder_name: str,
        uploaded_files: List,
        file_names: List[str],
        user,
        tag_ids: List[int] = None,
        *,
        chunk_size: int | None = None,
        overlap_size: int | None = None,
        processing_mode: str = DocumentProcessingMode.ADVANCED,
        tell_owner: bool = False,
    ) -> tuple[Folder, List[File]]:
        """
        Create a folder and upload files to it.

        Args:
            folder_name: Name of the folder
            uploaded_files: List of Django uploaded file objects
            file_names: List of file names
            user: User instance
            tag_ids: List of tag IDs to associate with files

        Returns:
            tuple: (Folder instance, List of File instances)
        """
        with transaction.atomic():
            folder = Folder.objects.create(name=folder_name, user=user)
            file_instances = FileUploadService.upload_files(
                uploaded_files,
                file_names,
                user,
                tag_ids,
                chunk_size=chunk_size,
                overlap_size=overlap_size,
                processing_mode=processing_mode,
                folder=folder,
                tell_owner=tell_owner,
            )

        return folder, file_instances

    @staticmethod
    def parse_tags(tags_data: str) -> List[int]:
        """
        Parse tags data from JSON string.

        Args:
            tags_data: JSON string containing tag IDs

        Returns:
            List of tag IDs
        """
        try:
            return json.loads(tags_data) if tags_data else []
        except json.JSONDecodeError:
            logger.warning(f"Invalid tags data: {tags_data}")
            return []

    @staticmethod
    def save_base64_image(
        base64_data: str,
        filename: str,
        mime_type: str,
        user=None,
        is_public: bool = False,
    ) -> Optional[File]:
        """
        Save a base64-encoded image as a File object.
        Used for saving images uploaded via websocket in chat.

        Args:
            base64_data: Base64 encoded image data (can include data URL prefix)
            filename: Original filename
            mime_type: MIME type of the image (e.g., 'image/jpeg')
            user: User who uploaded the image (None for public bots)
            is_public: Whether this is for a public bot conversation

        Returns:
            File object if successful, None otherwise
        """
        try:
            # Extract base64 data if it includes a data URL prefix
            # Format: data:image/jpeg;base64,/9j/4AAQ...
            if "," in base64_data:
                # Extract MIME type from data URL if present
                header, base64_data = base64_data.split(",", 1)
                if "data:" in header and ";base64" in header:
                    extracted_mime = header.replace("data:", "").replace(";base64", "")
                    if extracted_mime:
                        mime_type = extracted_mime

            # Decode base64 to bytes; keep only formats browsers and models read.
            image_bytes, converted_type = to_provider_image(
                base64.b64decode(base64_data), mime_type
            )
            if filename and converted_type != mime_type:
                filename = f"{Path(filename).stem}.png"
            mime_type = converted_type

            # Generate a unique filename if needed
            if not filename:
                ext = mime_type.split("/")[-1] if mime_type else "png"
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                filename = f"chat_upload_{timestamp}_{uuid.uuid4().hex[:8]}.{ext}"

            # Detect media type
            is_media, media_type = FileUploadService.detect_media_type(mime_type)

            storage_backend = StorageBackendChoice.LOCAL
            if user:
                storage_backend = getattr(
                    user, "storage_backend", StorageBackendChoice.LOCAL
                )

            # Create File object
            file_obj = File(
                user=user,  # Can be None for public bots
                name=filename,
                file_type=mime_type,
                size=len(image_bytes),
                status=FileStatus.PROCESSED,  # Media files don't need processing
                is_media=is_media,
                media_type=media_type or "image",
                is_generated=False,  # User-uploaded, not AI-generated
                storage_backend=storage_backend,
            )

            # Save the image file
            file_obj.file.save(filename, ContentFile(image_bytes), save=False)
            file_obj.save()

            log_msg = (
                f"Saved uploaded image as File ID: {file_obj.id}, name: {filename}"
            )
            if is_public:
                log_msg += " (public bot)"
            logger.info(log_msg)

            return file_obj

        except Exception as e:
            error_msg = f"Error saving uploaded image '{filename}': {str(e)}"
            logger.exception(error_msg)
            return None

    @staticmethod
    def save_base64_images(
        images: List[Dict[str, Any]], user=None, is_public: bool = False
    ) -> List[File]:
        """
        Save multiple base64-encoded images as File objects.

        Args:
            images: List of dicts with 'preview' (base64), 'name', and 'type' keys
            user: User who uploaded the images (None for public bots)
            is_public: Whether this is for a public bot conversation

        Returns:
            List of successfully saved File objects
        """
        saved_files = []

        for image_data in images:
            preview = image_data.get("preview", "")
            name = image_data.get("name", "")
            mime_type = image_data.get("type", "image/png")

            if not preview:
                logger.warning(f"Skipping image with no preview data: {name}")
                continue

            file_obj = FileUploadService.save_base64_image(
                base64_data=preview,
                filename=name,
                mime_type=mime_type,
                user=user,
                is_public=is_public,
            )

            if file_obj:
                saved_files.append(file_obj)

        return saved_files
