from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase

from billing.constants import TransactionTypeChoice
from billing.models import Transaction, Wallet
from notifications.models import Notification
from users.models import User


class WalletNewsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="low@example.test", password="x")
        Wallet.objects.update_or_create(
            user=self.user, defaults={"balance": Decimal("1.50")}
        )

    def move(self, amount, kind=TransactionTypeChoice.DEBIT):
        with self.captureOnCommitCallbacks(execute=True):
            Transaction.objects.create(
                user=self.user, amount=Decimal(amount), type=kind
            )
        return Notification.objects.count()

    def test_only_the_payment_that_crosses_the_line_is_news(self):
        self.assertEqual(self.move("0.40"), 0)
        self.assertEqual(self.move("0.30"), 1)
        self.assertIn("$0.80", Notification.objects.get().message)
        self.assertEqual(self.move("0.30"), 1)
        self.move("5", TransactionTypeChoice.CREDIT)
        self.assertEqual(self.move("5"), 2)

    def test_a_payment_stands_when_telling_about_it_fails(self):
        with patch(
            "billing.wallet_news.notify", side_effect=RuntimeError("down")
        ), self.assertLogs("django.test", "ERROR"):
            self.move("1")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("0.50"))
