"""Tells a user that their DARE wallet is about to run out."""

from decimal import Decimal

from django.utils.translation import gettext as _

from billing.constants import LOW_WALLET_USD
from notifications.constants import NotificationCategory
from notifications.services import notify


def announce_debit(user_id: int, before: Decimal, after: Decimal) -> None:
    """Speaks up only for the payment that takes the wallet below the line."""
    if not after < LOW_WALLET_USD <= before:
        return
    notify(
        user_id,
        title=_("Your DARE wallet is running low"),
        message=(
            _("It has ${balance} left.").format(balance=f"{after:.2f}")
            if after > 0
            else _("It is empty, so chats billed to it can't answer.")
        ),
        category=NotificationCategory.WARNING,
        path="/billing",
    )
