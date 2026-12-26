"""Copy a stored file into another account as an independent document."""

import os

from django.core.files.base import ContentFile
from django.db import transaction

from core.services.file_upload_service import FileUploadService
from files.constants import FileStatus
from files.models import File


def read_file_bytes(file: File) -> bytes:
    with file.file.open("rb") as stored:
        return stored.read()


def copy_file_to_user(original: File, user, content: bytes) -> File:
    """Give `user` their own copy of `original` holding `content`.

    The copy lives in the user's storage and is ingested under their account,
    so retrieval never reaches the original owner's index. Only `source_file`
    records where it came from.
    """
    copy = File(
        user=user,
        name=original.name,
        file_type=original.file_type,
        size=len(content),
        storage_backend=user.storage_backend,
        source_file=original,
        processing_mode=original.processing_mode,
        is_media=original.is_media,
        media_type=original.media_type,
        status=FileStatus.PROCESSED if original.is_media else FileStatus.PROCESSING,
        vector_db_source=None if original.is_media else user.vector_db,
        owner_awaits_result=not original.is_media,
    )
    copy.file.save(
        os.path.basename(original.file.name), ContentFile(content), save=False
    )
    copy.save()
    if not copy.is_media:
        # A job enqueued inside an open transaction can run before the row is visible.
        transaction.on_commit(lambda: FileUploadService.enqueue_processing(copy))
    return copy
