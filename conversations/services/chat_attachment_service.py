"""Documents dropped into a chat: stored unindexed, filed by chat, read in full."""

import logging
from pathlib import Path

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction

from conversations.constants import DEFAULT_CONVERSATION_TITLE
from conversations.models import Conversation
from core.services.document_parsing_service import DocumentParsingService
from core.services.file_readers import FLAT_TEXT_EXTENSIONS, UNREADABLE_DOCUMENT_ERRORS
from core.services.file_upload_service import FileUploadService
from files.models import File, Folder

logger = logging.getLogger(__name__)

MISC_FOLDER_NAME = "Misc files"


class InvalidChatAttachment(Exception):
    """A dropped file the chat cannot read in full."""


def attach_chat_files(
    conversation: Conversation, uploads: list[UploadedFile]
) -> list[File]:
    """Save the uploads unindexed and add them to the chat's full-text files.

    Text is read before anything is saved, so a file the chat could not read
    never reaches the user's files.
    """
    texts = [_readable_text(upload) for upload in uploads]
    with transaction.atomic():
        files = FileUploadService.upload_files(
            uploads,
            [upload.name for upload in uploads],
            conversation.user,
            index=False,
        )
        for file, text in zip(files, texts, strict=True):
            file.extracted_text = text
            file.save(update_fields=["extracted_text"])
        _chat_folder(conversation).files.add(*files)
        conversation.selected_file_ids = [
            *conversation.selected_file_ids,
            *(file.id for file in files),
        ]
        conversation.save(update_fields=["selected_file_ids"])
    return files


def _readable_text(upload: UploadedFile) -> str:
    valid, error = FileUploadService.validate_file(upload, upload.name)
    if not valid:
        raise InvalidChatAttachment(f"“{upload.name}”: {error}.")
    if FileUploadService.detect_media_type(upload.content_type)[0]:
        raise InvalidChatAttachment(
            f"“{upload.name}” is media; send images with your message."
        )
    if Path(upload.name).suffix.lower() not in FLAT_TEXT_EXTENSIONS:
        raise InvalidChatAttachment(
            f"“{upload.name}” can't be read in chat yet. Upload it in Sources."
        )
    try:
        text = DocumentParsingService.read_flat_text(upload.read(), upload.name)
    except UNREADABLE_DOCUMENT_ERRORS as error:
        logger.warning("Unreadable chat attachment %r: %s", upload.name, error)
        raise InvalidChatAttachment(
            f"Couldn't read the text in “{upload.name}”."
        ) from error
    finally:
        upload.seek(0)
    if not text.strip():
        raise InvalidChatAttachment(
            f"“{upload.name}” has no readable text. Upload it in Sources to run OCR."
        )
    return text


def _chat_folder(conversation: Conversation) -> Folder:
    untitled = conversation.title in (None, "", DEFAULT_CONVERSATION_TITLE)
    name = MISC_FOLDER_NAME if untitled else conversation.title
    folder, _ = Folder.objects.get_or_create(user=conversation.user, name=name)
    return folder
