"""Which files a chat may read.

A turn's file ids come from the browser, so they say what was picked and never
what may be opened.
"""

from typing import Any, Dict, Set

from django.db.models import Q, QuerySet

from core.services.sb_client import BotBillingConfig, SocraticBooksClient
from files.models import File

FILE_KEYS = ("file_ids", "embedding_ids", "media_ids")


class BotFilesUnavailable(RuntimeError):
    """Socratic Bots could not say which files a bot has."""


def conversation_files(conversation) -> QuerySet[File]:
    """The user's own files, plus those a forked chat came with."""
    allowed = Q(pk__in=conversation.shared_files.values("pk"))
    if conversation.user_id:
        allowed |= Q(user_id=conversation.user_id)
    return File.active_objects.filter(allowed)


def files_from_others(conversation, viewer) -> QuerySet[File]:
    """Files the chat shows its viewer besides the viewer's own."""
    if conversation.user_id == viewer.id:
        return File.active_objects.filter(shared_with_conversations=conversation)
    return conversation.files_in_use()


def hold_to_readable_files(message_data: Dict[str, Any], conversation) -> None:
    """Cut the turn's files down in place to those its chat may read."""
    for key in FILE_KEYS:
        message_data[key] = [int(file_id) for file_id in message_data.get(key) or ()]
    picked = {file_id for key in FILE_KEYS for file_id in message_data[key]}
    owner_id = conversation.file_owner_id
    readable: Set[int] = set()
    if picked:
        readable.update(
            conversation_files(conversation)
            .filter(pk__in=picked)
            .values_list("pk", flat=True)
        )
        if conversation.bot_id:
            bot = _bot_config(conversation.bot_id, picked - readable)
            owner_id = bot.owner_dare_user_id
            readable.update(
                File.active_objects.filter(
                    user_id=owner_id, pk__in=picked.intersection(bot.file_ids)
                ).values_list("pk", flat=True)
            )

    for key in FILE_KEYS:
        message_data[key] = [pk for pk in message_data[key] if pk in readable]
    # Whose files the turn may read besides the user's own.
    message_data["file_owner_id"] = owner_id


def _bot_config(bot_id: int, picked: Set[int]) -> BotBillingConfig:
    config = SocraticBooksClient.get_bot_billing_config(bot_id)
    if config is not None and not picked.issubset(config.file_ids):
        # The owner may have attached the file since the config was cached.
        config = SocraticBooksClient.reread_bot_billing_config(bot_id)
    if config is None:
        raise BotFilesUnavailable(f"No config for bot {bot_id}")
    return config
