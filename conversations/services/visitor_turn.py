"""What a signed-out visitor may decide about a turn with a public bot."""

from typing import Any, Dict

from billing.exceptions import BotModelUnavailable
from conversations.constants import ErrorMessage
from core.services.sb_client import SocraticBooksClient

VISITOR_FIELDS = ("message", "images", "message_id")


class BotSettingsUnavailable(RuntimeError):
    """Socratic Bots could not say how a bot is set up."""


def visitor_turn(data: Dict[str, Any], bot_id: int) -> Dict[str, Any]:
    """The visitor's words with the bot's saved settings.

    The bot's owner pays for the turn, so its model, prompts, files and limits
    come from Socratic Bots and never from the visitor's browser.
    """
    config = SocraticBooksClient.get_bot_billing_config(bot_id)
    if config is None or not config.chat_settings:
        raise BotSettingsUnavailable(ErrorMessage.BOT_SETTINGS_UNAVAILABLE)
    if not config.chat_settings.get("model_id"):
        raise BotModelUnavailable()
    written = {field: data[field] for field in VISITOR_FIELDS if field in data}
    return {**config.chat_settings, **written}
