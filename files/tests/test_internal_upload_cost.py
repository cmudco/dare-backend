"""A Socratic Bots transcript upload can carry what the voice session cost."""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from billing.constants import TransactionSourceChoice
from billing.models import Transaction, Wallet

KEY = "test-internal-key"


@override_settings(DARE_INTERNAL_KEY=KEY)
@patch("files.api.views.FileUploadService.upload_files", return_value=[])
class InternalUploadCostTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            email="owner@example.test", password="x"
        )
        self.client = APIClient()

    def upload(self, **extra):
        return self.client.post(
            "/api/internal/upload/",
            {
                "user_id": self.owner.id,
                "files": SimpleUploadedFile("t.pdf", b"%PDF"),
                **extra,
            },
            format="multipart",
            HTTP_X_INTERNAL_KEY=KEY,
        )

    def test_cost_is_charged_to_the_owner(self, _upload):
        Wallet.objects.update_or_create(
            user=self.owner, defaults={"balance": Decimal("1.00")}
        )
        response = self.upload(
            cost_usd="0.0731",
            cost_description="Voice session: Oral check",
            input_tokens="4021",
            output_tokens="880",
            model_name="gemini-4-live",
        )

        self.assertEqual(response.status_code, 201)
        charge = Transaction.objects.get(user=self.owner)
        self.assertEqual(charge.source, TransactionSourceChoice.VOICE_USAGE)
        self.assertEqual(charge.amount, Decimal("0.0731"))
        self.assertEqual(charge.message, "Voice session: Oral check")
        self.assertEqual(
            (charge.input_tokens, charge.output_tokens, charge.llm_name),
            (4021, 880, "gemini-4-live"),
        )
        self.assertEqual(Wallet.objects.get(user=self.owner).balance, Decimal("0.9269"))

    def test_upload_without_cost_charges_nothing(self, _upload):
        self.assertEqual(self.upload().status_code, 201)
        self.assertFalse(Transaction.objects.filter(user=self.owner).exists())

    def test_bad_cost_is_rejected_before_storing_the_file(self, upload):
        self.assertEqual(self.upload(cost_usd="lots").status_code, 400)
        upload.assert_not_called()
