import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from billing.models import Wallet
from core.services.billing_service import BillingService
from users.models import User


class BillingWalletLookupTests(SimpleTestCase):
    def setUp(self):
        self.user = User(pk=863)
        self.wallet = Wallet(user=self.user, balance=Decimal("2.00"))
        self.service = BillingService()

    async def test_stream_cancellation_is_not_masked_as_a_credit_error(self):
        with (
            patch(
                "core.services.billing_service.database_sync_to_async",
                return_value=AsyncMock(side_effect=asyncio.CancelledError),
            ),
            patch.object(Wallet.objects, "get_or_create") as create,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await self.service.check_streaming_credit_usage(self.user, None, {})

        create.assert_not_called()
