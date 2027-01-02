"""Sets DARE credit aside while a model call runs.

A call is charged when it ends, so without a hold every call started in the meantime
would see the same untouched balance.
"""

from datetime import timedelta
from decimal import Decimal
from typing import Optional

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from billing.models import CreditHold, Wallet

# Renewed on every step of a call; only a crash or a long wait for the user outlives it.
HOLD_LIFETIME = timedelta(minutes=30)


def _held(user, holds: Q = Q()) -> Decimal:
    running = CreditHold.objects.filter(holds, user=user, expires_at__gt=timezone.now())
    return running.aggregate(total=Sum("amount"))["total"] or Decimal("0")


def _balance(user, *, lock: bool = False) -> Decimal:
    wallets = Wallet.objects.select_for_update() if lock else Wallet.objects
    wallet, _ = wallets.get_or_create(user=user)
    return wallet.balance


def free_credit(user) -> Decimal:
    """What the user can still spend, next to the calls already running."""
    return max(_balance(user) - _held(user), Decimal("0"))


class RunningCharge:
    """One call's share of a wallet, from before it is sent until it is charged."""

    def __init__(self, user) -> None:
        self._user = user
        self._hold_id: Optional[int] = None

    @transaction.atomic
    def begin(self, expected: Decimal, *, minimum: Decimal) -> bool:
        """Set ``expected`` aside, unless the other calls leave less than ``minimum``.

        Only the minimum has to fit, so a long chat can still use up a small balance.
        """
        balance = _balance(self._user, lock=True)
        if balance - _held(self._user, ~Q(pk=self._hold_id)) < minimum:
            return False
        self._set_aside(expected)
        return True

    @transaction.atomic
    def covers(self, cost: Decimal) -> bool:
        """Whether the wallet still pays for the call now that it has cost ``cost``.

        Calls that began earlier go first: when credit runs short the newest one
        stops, and not all of them.
        """
        balance = _balance(self._user, lock=True)
        self._set_aside(cost)
        return cost + _held(self._user, Q(pk__lt=self._hold_id)) <= balance

    def end(self) -> None:
        """Give the credit back, and clear what a crash left behind."""
        CreditHold.objects.filter(
            Q(pk=self._hold_id) | Q(user=self._user, expires_at__lte=timezone.now())
        ).delete()

    def _set_aside(self, amount: Decimal) -> None:
        # Runs under the wallet's lock, which all calls of this payer wait for.
        hold = CreditHold(
            pk=self._hold_id,
            user=self._user,
            amount=amount,
            expires_at=timezone.now() + HOLD_LIFETIME,
        )
        hold.save()
        self._hold_id = hold.pk
