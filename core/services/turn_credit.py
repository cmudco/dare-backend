"""The DARE credit one model call may use, checked before, during and after it runs."""

from decimal import Decimal
from typing import Any, Callable, Dict, Optional, Tuple

from channels.db import database_sync_to_async

from api_keys.constants import BillingModeChoice
from billing.holds import RunningCharge

# What a reply usually writes. Together with its real prompt this is the credit set
# aside for it; a longer one is caught by the checks while it runs.
EXPECTED_OUTPUT_TOKENS = 4000

NO_CREDIT = {
    "error": "insufficient_balance",
    "message": "Insufficient balance to continue",
}

Verdict = Tuple[bool, Optional[Dict[str, Any]]]


class TurnCredit:
    """One call's credit. ``find_payer`` names the user whose DARE wallet pays for
    it, or None when no DARE wallet does."""

    def __init__(self, billing_service, llm, find_payer: Callable[[], Any]) -> None:
        self._billing = billing_service
        self._llm = llm
        self._find_payer = find_payer
        self._charge: Optional[RunningCharge] = None

    async def expect(self, input_tokens: int = 0) -> Verdict:
        """Set credit aside for a call with this prompt, before it is sent."""
        minimum = self._billing.typical_cost(self._llm)
        if minimum <= 0:
            return True, None
        cost = self._billing.price(
            self._llm,
            {"input_tokens": input_tokens, "output_tokens": EXPECTED_OUTPUT_TOKENS},
        )
        return await self._ask(
            lambda charge: charge.begin(max(cost, minimum), minimum=minimum)
        )

    async def check(self, usage_totals: Dict[str, Any]) -> Verdict:
        """Whether a running call may go on, given what it has used so far."""
        if usage_totals.get("billing_mode") == BillingModeChoice.OWN_API:
            return True, None
        cost = self._billing.price(self._llm, usage_totals)
        if cost <= Decimal("0"):
            return True, None
        return await self._ask(lambda charge: charge.covers(cost))

    @database_sync_to_async
    def release(self) -> None:
        """Give back what was set aside, once the call is charged or has failed.

        It looks on the database thread, where a Stop may have left ``_ask`` running.
        """
        if self._charge is not None:
            self._charge.end()
            self._charge = None

    @database_sync_to_async
    def _ask(self, question: Callable[[RunningCharge], bool]) -> Verdict:
        if self._charge is None:
            payer = self._find_payer()
            if payer is None:
                return True, None
            self._charge = RunningCharge(payer)
        return (True, None) if question(self._charge) else (False, NO_CREDIT)
