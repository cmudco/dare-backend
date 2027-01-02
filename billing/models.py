import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db import transaction as db_transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from api_keys.constants import BillingModeChoice
from api_keys.models import UserProviderAPIKey
from assessments.services.lock import assessment_group_id
from billing.constants import (
    DEFAULT_REFILL_AMOUNT,
    DEFAULT_REFILL_PERIOD_DAYS,
    LiteLLMKeySourceChoice,
    TransactionSourceChoice,
    TransactionTypeChoice,
    UserWalletPreferenceTypeChoice,
)
from billing.wallet_news import announce_debit, wallet_filled
from common.models import TimeStampMixin
from conversations.models import LLM
from core.fields import EncryptedCharField
from notifications.services import announce
from users.constants import AuthSourceChoice
from users.models import AccessCodeGroup, User


def validate_non_negative(instance, field_name):
    value = getattr(instance, field_name)
    if value is not None and value < 0:
        raise ValidationError({field_name: _("This amount cannot be negative.")})


class SystemRefillPolicy(TimeStampMixin):
    """
    Singleton holding the platform-wide default refill amount and period.
    Edited via Django admin; seeded with $5 / 30 days to preserve existing behaviour.
    """

    refill_amount = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        default=Decimal(DEFAULT_REFILL_AMOUNT),
        verbose_name=_("Default Refill Amount (USD)"),
        help_text=_(
            "Platform-wide default refill amount applied to every user whose group/override does not specify one."
        ),
    )
    refill_period_days = models.PositiveIntegerField(
        default=DEFAULT_REFILL_PERIOD_DAYS,
        verbose_name=_("Default Refill Period (days)"),
        help_text=_("Platform-wide default number of days between automatic refills."),
    )
    refill_cap = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Default Refill Cap (USD)"),
        help_text=_(
            "Scheduled refills top a wallet up to this balance and never past it. "
            "Blank means the refill amount is the ceiling, so balances never stack."
        ),
    )

    class Meta:
        verbose_name = _("System Refill Policy")
        verbose_name_plural = _("System Refill Policy")

    def clean(self):
        if self.refill_amount is not None and self.refill_amount < 0:
            raise ValidationError(
                {"refill_amount": _("Refill amount cannot be negative.")}
            )
        if self.refill_period_days is not None and self.refill_period_days < 1:
            raise ValidationError(
                {"refill_period_days": _("Refill period must be at least 1 day.")}
            )
        validate_non_negative(self, "refill_cap")

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        """Return the singleton, creating it with defaults if absent."""
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return f"System refill: ${self.refill_amount} every {self.refill_period_days} day(s)"


class GroupWallet(TimeStampMixin):
    """
    Per-group wallet holding the budget a group owner manages, plus optional
    group-level overrides of refill amount / period. Member refills debit
    `budget_balance`; when it hits zero, refills pause until refunded.
    """

    group = models.OneToOneField(
        AccessCodeGroup,
        on_delete=models.CASCADE,
        related_name="group_wallet",
        verbose_name=_("Access Code Group"),
        help_text=_("The access code group this wallet configuration belongs to."),
    )
    budget_balance = models.DecimalField(
        max_digits=15,
        decimal_places=6,
        default=Decimal("0.00"),
        verbose_name=_("Budget Balance (USD)"),
        help_text=_(
            "Budget assigned to this group. Drained by scheduled refills and one-off "
            "allocations to members. Refills pause when this reaches zero."
        ),
    )
    refill_amount = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Group Refill Amount (USD)"),
        help_text=_(
            "Per-member refill amount for this group. Null means inherit the system default."
        ),
    )
    refill_period_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Group Refill Period (days)"),
        help_text=_(
            "Days between automatic refills for members of this group. Null means inherit the system default."
        ),
    )
    refill_cap = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Group Refill Cap (USD)"),
        help_text=_(
            "Scheduled refills top each member up to this balance and never past it; "
            "the group budget is charged only for what is added. Null means inherit "
            "the system default."
        ),
    )
    litellm_member_cap = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("LiteLLM Spend Limit per Member (USD)"),
        help_text=_(
            "Most each member may spend, in total, through this group's LiteLLM "
            "keys. Measured at DARE's reference rates. Null means no limit."
        ),
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_("Active"),
        help_text=_(
            "When inactive, scheduled refills are paused for all members of this group."
        ),
    )

    class Meta:
        verbose_name = _("Group Wallet")
        verbose_name_plural = _("Group Wallets")

    def clean(self):
        if self.refill_amount is not None and self.refill_amount < 0:
            raise ValidationError(
                {"refill_amount": _("Refill amount cannot be negative.")}
            )
        if self.refill_period_days is not None and self.refill_period_days < 1:
            raise ValidationError(
                {"refill_period_days": _("Refill period must be at least 1 day.")}
            )
        if self.budget_balance is not None and self.budget_balance < 0:
            raise ValidationError(
                {"budget_balance": _("Budget balance cannot be negative.")}
            )
        validate_non_negative(self, "refill_cap")
        validate_non_negative(self, "litellm_member_cap")

    @property
    def display_budget(self):
        return (
            f"${self.budget_balance:.2f}"
            if self.budget_balance is not None
            else "$0.00"
        )

    def __str__(self):
        return f"GroupWallet<{self.group.access_code}> budget={self.display_budget}"


class UserRefillOverride(TimeStampMixin):
    """
    Per-user override of refill amount and/or period. Either field may be null
    to fall through to the group's value (or the system default). Set by admins
    platform-wide or by group owners for members of their own group.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="refill_override",
        verbose_name=_("User"),
        help_text=_("The user whose refill policy is being overridden."),
    )
    refill_amount = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Refill Amount (USD)"),
        help_text=_(
            "Custom refill amount for this user. Null means inherit from group/system."
        ),
    )
    refill_period_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Refill Period (days)"),
        help_text=_(
            "Custom period between refills for this user. Null means inherit from group/system."
        ),
    )
    refill_cap = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Refill Cap (USD)"),
        help_text=_(
            "Custom balance ceiling for scheduled refills. Null means inherit from group/system."
        ),
    )
    litellm_cap = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("LiteLLM Spend Limit (USD)"),
        help_text=_(
            "Custom limit on this user's total spend through their group's LiteLLM "
            "keys. Null means inherit the group's per-member limit."
        ),
    )
    reason = models.CharField(
        max_length=255,
        blank=True,
        verbose_name=_("Reason"),
        help_text=_("Audit note explaining why this override exists."),
    )
    set_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="refill_overrides_set",
        verbose_name=_("Set By"),
        help_text=_("Admin or group owner who created or last updated this override."),
    )

    class Meta:
        verbose_name = _("User Refill Override")
        verbose_name_plural = _("User Refill Overrides")

    def clean(self):
        if self.refill_amount is not None and self.refill_amount < 0:
            raise ValidationError(
                {"refill_amount": _("Refill amount cannot be negative.")}
            )
        if self.refill_period_days is not None and self.refill_period_days < 1:
            raise ValidationError(
                {"refill_period_days": _("Refill period must be at least 1 day.")}
            )
        validate_non_negative(self, "refill_cap")
        validate_non_negative(self, "litellm_cap")

    @property
    def is_empty(self) -> bool:
        """True when every field inherits, so the row no longer overrides anything."""
        return (
            self.refill_amount is None
            and self.refill_period_days is None
            and self.refill_cap is None
            and self.litellm_cap is None
            and not self.reason
        )

    def __str__(self):
        parts = []
        if self.refill_amount is not None:
            parts.append(f"${self.refill_amount}")
        if self.refill_period_days is not None:
            parts.append(f"{self.refill_period_days}d")
        if self.refill_cap is not None:
            parts.append(f"cap ${self.refill_cap}")
        if self.litellm_cap is not None:
            parts.append(f"LiteLLM ${self.litellm_cap}")
        detail = "/".join(parts) if parts else "inherit"
        return f"Override<{self.user.email}: {detail}>"


class Wallet(TimeStampMixin):
    """
    Model for user wallets.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="wallet",
        verbose_name=("User"),
        help_text=("The user associated with this wallet"),
    )
    balance = models.DecimalField(
        max_digits=15,
        decimal_places=6,
        default=Decimal("5.00"),
        verbose_name=("Balance"),
        help_text=("Wallet balance in USD"),
    )
    last_refill_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Last Refill At"),
        help_text=_(
            "Timestamp of the most recent scheduled refill for this user. "
            "Used by the scheduler to determine when the next refill is due."
        ),
    )

    class Meta:
        verbose_name = "Wallet"
        verbose_name_plural = "Wallets"

    @property
    def display_balance(self):
        """
        Returns the balance formatted as USD.
        """
        return f"${self.balance:.2f}" if self.balance else ("No balance")

    def __str__(self):
        """
        Returns a string representation of the wallet.
        """
        return f"Wallet of {self.user.email} with balance {self.display_balance}"


def format_usd(value):
    """Render a USD figure, keeping sub-cent amounts legible rather than $0.00."""
    if value is None:
        return "No amount"
    if value == Decimal("0"):
        return "$0.00"
    if abs(value) >= Decimal("0.01"):
        return f"${value:.2f}"
    if abs(value) < Decimal("0.0000001"):
        return f"${value:.8e}"
    return f"${value.normalize()}"


class Transaction(TimeStampMixin):
    """
    Model for transactions in the wallet.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="transactions",
        verbose_name=("User"),
        help_text=("The user associated with this transaction"),
    )
    message = models.TextField(
        blank=True,
        verbose_name=("Message"),
        help_text=("Description of the transaction"),
    )

    llm = models.ForeignKey(
        LLM,
        on_delete=models.SET_NULL,
        related_name="transactions",
        verbose_name=("Model"),
        help_text=("Model used in the transaction"),
        null=True,
        blank=True,
    )
    llm_name = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name=("Model Name"),
        help_text=("Name of the LLM model used (stored for historical reference)"),
    )
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        verbose_name=("Amount"),
        help_text=("Transaction amount in USD"),
    )
    reference_amount = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Reference Amount"),
        help_text=_(
            "What this call would have cost at DARE's own rates, for usage "
            "reporting only. Set on externally-billed calls, where `amount` is "
            "zero because the wallet was never debited. Null when no DARE-side "
            "model matches."
        ),
    )
    type = models.IntegerField(
        choices=TransactionTypeChoice.choices,
        verbose_name=("Transaction Type"),
        help_text=("Type of the transaction: debit or credit"),
    )
    source = models.CharField(
        max_length=30,
        choices=TransactionSourceChoice.choices,
        default=TransactionSourceChoice.OTHER,
        verbose_name=_("Source"),
        help_text=_("Origin of this transaction for reporting and auditing."),
    )
    related_group = models.ForeignKey(
        AccessCodeGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transactions",
        verbose_name=_("Related Group"),
        help_text=_("Access code group this transaction is associated with, if any."),
    )
    related_transaction = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="related_from",
        verbose_name=_("Related Transaction"),
        help_text=_(
            "Paired transaction — for example, the informational owner row linked to a member's allocation credit."
        ),
    )
    input_tokens = models.PositiveIntegerField(
        null=True,
        blank=True,
        default=0,
        verbose_name=("Input Tokens"),
        help_text=("Number of input tokens used in the transaction"),
    )
    output_tokens = models.PositiveIntegerField(
        null=True,
        blank=True,
        default=0,
        verbose_name=("Output Tokens"),
        help_text=("Number of output tokens used in the transaction"),
    )
    cached_input_tokens = models.PositiveIntegerField(
        null=True,
        blank=True,
        default=0,
        verbose_name=("Cached Input Tokens"),
        help_text=("Input tokens the provider served from its prompt cache"),
    )
    billing_mode = models.CharField(
        max_length=20,
        choices=BillingModeChoice.choices,
        default=BillingModeChoice.WALLET,
        verbose_name=("Billing Mode"),
        help_text=("Billing mode used for this transaction: wallet or own API keys"),
    )
    platform = models.CharField(
        max_length=50,
        choices=AuthSourceChoice.choices,
        default=AuthSourceChoice.DARE,
        verbose_name=("Platform"),
        help_text=("Platform where this transaction originated: DARE or SocraticBots"),
    )

    # Bot attribution (only populated for bot-driven transactions; Socratic Bots
    # owns the Bot table so we keep these as plain ints, not FKs across DBs).
    bot_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name=_("Bot ID"),
        help_text=_(
            "Socratic Bot ID (SocraticBooks-owned), set when the call was made through a deployed bot."
        ),
    )
    bot_owner = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="bot_owned_transactions",
        verbose_name=_("Bot Owner"),
        help_text=_(
            "DARE user who owns the Socratic Bot this call was attributed to. Used by the owner usage dashboard."
        ),
    )
    fallback_reason = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        verbose_name=_("Fallback Reason"),
        help_text=_(
            "When the wallet router couldn't honor the user's preferred wallet (e.g. BYO_PROVIDER_MISSING, LITELLM_EXPIRED), this records why DARE billed instead."
        ),
    )

    # Energy/environmental impact tracking
    energy_wh = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=("Energy (Wh)"),
        help_text=("Estimated energy consumption in Watt-hours"),
    )
    carbon_g = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=("Carbon (g CO2e)"),
        help_text=("Estimated carbon emissions in grams CO2 equivalent"),
    )
    water_ml = models.DecimalField(
        max_digits=10,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=("Water (mL)"),
        help_text=("Estimated water usage in milliliters"),
    )

    class Meta:
        verbose_name = "Transaction"
        verbose_name_plural = "Transactions"

    @property
    def display_amount(self):
        return format_usd(self.amount)

    @property
    def display_reference_amount(self):
        """Formatted reference cost, or None when there is nothing to show."""
        if self.reference_amount is None:
            return None
        return format_usd(self.reference_amount)

    def save(self, *args, allow_overdraft=False, **kwargs):
        """
        Override save to debit/credit the wallet atomically alongside the row insert.

        Platform-specific behavior:
        - DARE transactions: Deduct from/add to user's wallet balance
        - SocraticBots transactions: Record only (no wallet impact)

        Wallet-mode-specific behavior:
        - WALLET: debit/credit the user's DARE wallet
        - OWN_API (BYO) or LITELLM: record the transaction for analytics only;
          the cost is paid externally so the DARE wallet balance is untouched.

        Concurrency: the wallet mutation is wrapped in `transaction.atomic()` with
        `select_for_update()` on the Wallet row and an F() expression for the
        balance change so two concurrent debits cannot both pass the balance
        check and overspend unless explicitly settling an already incurred charge.
        """
        is_new = self.pk is None

        if not is_new:
            super().save(*args, **kwargs)
            return

        if self.llm and not self.llm_name:
            self.llm_name = self.llm.name

        external_billing = self.billing_mode in (
            BillingModeChoice.OWN_API,
            BillingModeChoice.LITELLM,
        )

        wallet_affecting = (
            self.platform == AuthSourceChoice.DARE and not external_billing
        )

        if not wallet_affecting:
            # SocraticBots / external-billing transactions are recorded but
            # don't affect the DARE wallet balance.
            super().save(*args, **kwargs)
            return

        with db_transaction.atomic():
            wallet = Wallet.objects.select_for_update().filter(user=self.user).first()
            if wallet is None:
                # First-call lazy creation; immediately re-lock so subsequent
                # mutations within this transaction operate on the locked row.
                Wallet.objects.create(user=self.user, balance=Decimal("5.00"))
                wallet = Wallet.objects.select_for_update().get(user=self.user)

            if self.type == TransactionTypeChoice.DEBIT:
                if wallet.balance < self.amount and not allow_overdraft:
                    raise ValidationError(
                        {
                            "error": ["insufficient_balance"],
                            "message": ["Insufficient wallet balance"],
                            "current_balance": [str(wallet.balance)],
                            "required_amount": [str(self.amount)],
                        }
                    )
                Wallet.objects.filter(pk=wallet.pk).update(
                    balance=F("balance") - self.amount
                )
                announce(
                    announce_debit,
                    self.user_id,
                    wallet.balance,
                    wallet.balance - self.amount,
                )
            elif self.type == TransactionTypeChoice.CREDIT:
                Wallet.objects.filter(pk=wallet.pk).update(
                    balance=F("balance") + self.amount
                )
                announce(wallet_filled, self.user_id, wallet.balance + self.amount)

            super().save(*args, **kwargs)

    def __str__(self):
        """
        Returns a string representation of the transaction.
        """
        token_info = (
            f", {self.input_tokens} input, {self.output_tokens} output tokens"
            if self.input_tokens is not None and self.output_tokens is not None
            else ""
        )
        model_info = f" ({self.llm_name})" if self.llm_name else ""
        return f"{self.user.email}: {self.get_type_display()} - {self.display_amount}{model_info}{token_info}"


class CreditHold(models.Model):
    """Credit set aside for a model call that is still running.

    Calls that run at the same time are each compared with what the others leave, so
    together they can't spend the same balance twice. See ``billing.holds``.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="credit_holds",
        help_text=_("Whose DARE wallet pays for the call."),
    )
    amount = models.DecimalField(
        max_digits=20,
        decimal_places=10,
        help_text=_("What the call is expected to cost, or has cost so far."),
    )
    expires_at = models.DateTimeField(
        help_text=_("When a hold left behind by a crash stops counting."),
    )

    def __str__(self):
        return f"{self.user_id}: {format_usd(self.amount)} held"


class LiteLLMKey(TimeStampMixin):
    """
    Credential row representing a LiteLLM proxy key the user can route LLM
    calls through. Sourced either by the user themselves (`USER`) or issued
    by an admin to a single user (`ADMIN_USER`) or to an entire AccessCodeGroup
    (`ADMIN_GROUP`). Group keys are gated by AccessCodeGroup membership at
    query time — leaving the group hides the key implicitly.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(
        max_length=128,
        verbose_name=_("Label"),
        help_text=_(
            "Human-readable name to disambiguate keys (e.g. 'Personal' or 'PHIL 101 - Spring 2026')."
        ),
    )
    base_url = models.URLField(
        verbose_name=_("Base URL"),
        help_text=_("LiteLLM proxy URL — e.g. https://litellm-proxy.example.com."),
    )
    api_key = EncryptedCharField(
        max_length=500,
        verbose_name=_("API Key"),
        help_text=_("LiteLLM proxy API key (stored encrypted using AES-256)."),
    )
    source = models.CharField(
        max_length=16,
        choices=LiteLLMKeySourceChoice.choices,
        verbose_name=_("Source"),
        help_text=_(
            "Where the key originated — user self-served, admin-issued to a user, or admin-issued to a group."
        ),
    )
    owner_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="litellm_keys_owned",
        verbose_name=_("Owner User"),
        help_text=_("Set when source=USER. The user who self-served this key."),
    )
    assigned_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="litellm_keys_assigned",
        verbose_name=_("Assigned User"),
        help_text=_(
            "Set when source=ADMIN_USER. The user the admin assigned this key to."
        ),
    )
    source_group = models.ForeignKey(
        AccessCodeGroup,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="litellm_keys",
        verbose_name=_("Source Group"),
        help_text=_(
            "Set when source=ADMIN_GROUP. The cohort whose members all have access to this key."
        ),
    )
    background_model = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("Background Model"),
        help_text=_(
            "Model this proxy serves for conversation titles, summaries, "
            "memory extraction, and retrieval query analysis. Blank falls "
            "back to DARE's configured background model."
        ),
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Expires At"),
        help_text=_(
            "Optional hard expiry. Past expiry hides the key from the user's wallet list."
        ),
    )
    gateway_spend = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Gateway-Reported Spend (USD)"),
        help_text=_(
            "The key's total spend as the LiteLLM gateway reports it in response "
            "headers. The gateway's own figure, used to check DARE's estimates. "
            "Keeps the highest value seen, because replicas can report stale totals."
        ),
    )
    gateway_max_budget = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name=_("Gateway-Reported Budget (USD)"),
        help_text=_(
            "The key's hard budget as the gateway reports it. Null when unset."
        ),
    )
    gateway_reported_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Gateway Report Received At"),
        help_text=_("When a gateway response last reported this key's spend."),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("Created By"),
        help_text=_("User who created this record (admin or self)."),
    )

    class Meta:
        verbose_name = _("LiteLLM Key")
        verbose_name_plural = _("LiteLLM Keys")
        constraints = [
            models.CheckConstraint(
                name="litellm_source_owner_consistency",
                condition=(
                    (
                        Q(source=LiteLLMKeySourceChoice.USER)
                        & Q(owner_user__isnull=False)
                        & Q(assigned_user__isnull=True)
                        & Q(source_group__isnull=True)
                    )
                    | (
                        Q(source=LiteLLMKeySourceChoice.ADMIN_USER)
                        & Q(assigned_user__isnull=False)
                        & Q(owner_user__isnull=True)
                        & Q(source_group__isnull=True)
                    )
                    | (
                        Q(source=LiteLLMKeySourceChoice.ADMIN_GROUP)
                        & Q(source_group__isnull=False)
                        & Q(owner_user__isnull=True)
                        & Q(assigned_user__isnull=True)
                    )
                ),
            ),
        ]
        indexes = [
            models.Index(fields=["owner_user"]),
            models.Index(fields=["assigned_user"]),
            models.Index(fields=["source_group"]),
        ]

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @staticmethod
    def normalize_base_url(raw: str) -> str:
        """Canonicalize ``base_url`` to the OpenAI-SDK API root.

        LiteLLM proxies are OpenAI-compatible at ``<host>/v1/...``. Both the
        probe (``GET /v1/models``) and the dispatcher (``AsyncOpenAI(...)``,
        which appends ``/chat/completions`` to ``base_url``) expect the URL
        to end in ``/v1``. We normalize once at storage so every consumer
        reads the same canonical form — single source of truth.
        """
        cleaned = (raw or "").strip().rstrip("/")
        if not cleaned:
            return cleaned
        if cleaned.endswith("/v1"):
            return cleaned
        return cleaned + "/v1"

    def save(self, *args, **kwargs):
        self.base_url = self.normalize_base_url(self.base_url)
        super().save(*args, **kwargs)

    @classmethod
    def visible_for_user(cls, user):
        """
        Queryset of non-expired keys the given user has access to:
        their own self-served keys, admin-assigned individual keys, and
        ADMIN_GROUP keys of the group they belong to (``access_code_group``)
        or own (``group_owner``). An owner runs the course on the same key as
        its members without having to join it, and a student sitting another
        group's assessment runs it on that group's key.
        """
        now = timezone.now()
        not_expired = Q(expires_at__isnull=True) | Q(expires_at__gt=now)
        group_ids = {
            getattr(user, "access_code_group_id", None),
            assessment_group_id(user),
        } - {None}

        owned_or_assigned = (
            Q(source=LiteLLMKeySourceChoice.USER, owner_user=user)
            | Q(source=LiteLLMKeySourceChoice.ADMIN_USER, assigned_user=user)
            | Q(
                source=LiteLLMKeySourceChoice.ADMIN_GROUP,
                source_group__group_owner=user,
            )
        )
        if group_ids:
            owned_or_assigned = owned_or_assigned | Q(
                source=LiteLLMKeySourceChoice.ADMIN_GROUP,
                source_group_id__in=group_ids,
            )

        return (
            cls.objects.filter(not_expired)
            .filter(owned_or_assigned)
            .select_related("source_group")
            .distinct()
        )

    def __str__(self):
        return f"LiteLLMKey<{self.label} / {self.get_source_display()}>"


class LiteLLMSpend(TimeStampMixin):
    """Running total of what one user has spent through one LiteLLM key.

    Kept as a counter rather than summed from Transaction on read: the wallet
    chip renders on every page, and an aggregate over a growing transaction
    table would get slower for exactly the heaviest users. Incremented in the
    same place the Transaction is written, so the two cannot drift.

    Amounts are reference costs — what the calls would have cost at DARE's
    rates. Nothing here is charged; the user pays their proxy account directly.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="litellm_spend",
        verbose_name=_("User"),
    )
    litellm_key = models.ForeignKey(
        "billing.LiteLLMKey",
        on_delete=models.CASCADE,
        related_name="spend_records",
        verbose_name=_("LiteLLM Key"),
    )
    total_reference_amount = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        default=Decimal("0.000000"),
        verbose_name=_("Total Reference Amount"),
        help_text=_(
            "Cumulative reference cost of calls this user made through this "
            "key, in USD. Reporting only — never charged."
        ),
    )
    call_count = models.PositiveIntegerField(
        default=0,
        verbose_name=_("Call Count"),
        help_text=_("Number of calls counted into the total."),
    )

    class Meta:
        unique_together = ("user", "litellm_key")
        verbose_name = _("LiteLLM Spend")
        verbose_name_plural = _("LiteLLM Spend")

    def __str__(self):
        return f"LiteLLMSpend<{self.user.email} / {self.litellm_key.label}: {self.total_reference_amount}>"


class MemberLimitAlert(TimeStampMixin):
    """One stretch of a member being blocked by their gateway limit.

    Opening it tells the owner; closing it, once a raised or removed limit lets
    the member send again, tells the member. At most one is open per member and
    group, so a member who keeps retrying does not flood the owner.
    """

    group = models.ForeignKey(
        AccessCodeGroup,
        on_delete=models.CASCADE,
        related_name="member_limit_alerts",
        verbose_name=_("Group"),
    )
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="limit_alerts",
        verbose_name=_("Member"),
    )
    limit = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        verbose_name=_("Limit (USD)"),
        help_text=_("The spend limit the member had used up when they were blocked."),
    )
    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Resolved At"),
        help_text=_("When a limit change let the member send again; empty while blocked."),
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["group", "member"],
                condition=Q(resolved_at__isnull=True),
                name="one_open_member_limit_alert",
            )
        ]
        verbose_name = _("Member Limit Alert")
        verbose_name_plural = _("Member Limit Alerts")

    def __str__(self):
        return f"MemberLimitAlert<{self.member.email} / {self.group.access_code}: {self.limit}>"


class UserWalletPreference(TimeStampMixin):
    """
    Per-user pointer to the active wallet for routing LLM calls. Created with
    default DARE when the user is created. The router (`billing.wallet_router`)
    consults this on every call; admin-side changes self-heal here on the next
    request.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="wallet_preference",
        verbose_name=_("User"),
    )
    active_wallet_type = models.CharField(
        max_length=16,
        choices=UserWalletPreferenceTypeChoice.choices,
        default=UserWalletPreferenceTypeChoice.DARE,
        verbose_name=_("Active Wallet Type"),
    )
    active_wallet_ref_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        verbose_name=_("Active Wallet Reference"),
        help_text=_(
            "Identifier of the active wallet within its type table — "
            "UserProviderAPIKey.id (BYO) or LiteLLMKey.id (LITELLM). "
            "Null for DARE."
        ),
    )

    class Meta:
        verbose_name = _("User Wallet Preference")
        verbose_name_plural = _("User Wallet Preferences")

    def clean(self):
        wallet_type = self.active_wallet_type
        ref_id = self.active_wallet_ref_id

        if wallet_type == UserWalletPreferenceTypeChoice.DARE:
            if ref_id not in (None, ""):
                raise ValidationError(
                    {
                        "active_wallet_ref_id": _(
                            "DARE wallet must not have a ref_id."
                        ),
                    }
                )
            return

        if wallet_type == UserWalletPreferenceTypeChoice.BYO:
            # Local import — feature_flags imports billing models indirectly via
            # users.AccessCodeGroup, so a top-level import would risk an app-load cycle.
            from feature_flags.services import is_flag_enabled_for_user

            if not is_flag_enabled_for_user(self.user, "enable_byok"):
                raise ValidationError(
                    {
                        "active_wallet_type": _(
                            "BYO wallet type is currently disabled platform-wide."
                        ),
                    }
                )

            # Collective BYO: ref_id is None ⇒ "use whichever BYO key matches
            # the requested provider at dispatch time." Validate that the user
            # has at least one populated BYO key configured.
            if not ref_id:
                has_any_byo = (
                    UserProviderAPIKey.active_objects.filter(user=self.user)
                    .exclude(api_key__isnull=True)
                    .exclude(api_key="")
                    .exists()
                )
                if not has_any_byo:
                    raise ValidationError(
                        {
                            "active_wallet_ref_id": _(
                                "Add at least one BYO provider key before setting BYO active."
                            ),
                        }
                    )
                return

            # Legacy specific-key BYO mode.
            try:
                ref_pk = int(ref_id)
            except (TypeError, ValueError):
                raise ValidationError(
                    {"active_wallet_ref_id": _("BYO ref_id must be an integer pk.")}
                )
            byo_qs = UserProviderAPIKey.active_objects.filter(pk=ref_pk, user=self.user)
            byo_row = byo_qs.first()
            if byo_row is None:
                raise ValidationError(
                    {
                        "active_wallet_ref_id": _("BYO key not found for this user."),
                    }
                )
            if not byo_row.has_key:
                raise ValidationError(
                    {
                        "active_wallet_ref_id": _(
                            "BYO key is empty — add a key value before setting it active."
                        ),
                    }
                )
            return

        if wallet_type == UserWalletPreferenceTypeChoice.LITELLM:
            from feature_flags.services import is_flag_enabled_for_user

            if not is_flag_enabled_for_user(self.user, "enable_litellm_wallet"):
                raise ValidationError(
                    {
                        "active_wallet_type": _(
                            "LiteLLM wallet type is currently disabled."
                        ),
                    }
                )
            if not ref_id:
                raise ValidationError(
                    {"active_wallet_ref_id": _("LiteLLM wallet requires a ref_id.")}
                )
            if not LiteLLMKey.visible_for_user(self.user).filter(pk=ref_id).exists():
                raise ValidationError(
                    {
                        "active_wallet_ref_id": _(
                            "LiteLLM key not visible to this user (expired, missing, or unauthorized)."
                        ),
                    }
                )

    def save(self, *args, **kwargs):
        # The one-per-user rule is left to the database so a concurrent insert
        # raises IntegrityError, which get_or_create retries as a lookup.
        self.full_clean(validate_unique=False)
        super().save(*args, **kwargs)

    @classmethod
    def get_or_create_for(cls, user):
        pref, _created = cls.objects.get_or_create(
            user=user,
            defaults={
                "active_wallet_type": UserWalletPreferenceTypeChoice.DARE,
                "active_wallet_ref_id": None,
            },
        )
        return pref

    def reset_to_dare(self, save: bool = True):
        self.active_wallet_type = UserWalletPreferenceTypeChoice.DARE
        self.active_wallet_ref_id = None
        if save:
            self.save(
                update_fields=[
                    "active_wallet_type",
                    "active_wallet_ref_id",
                    "updated_at",
                ]
            )

    def __str__(self):
        ref = f":{self.active_wallet_ref_id}" if self.active_wallet_ref_id else ""
        return f"WalletPref<{self.user.email} -> {self.active_wallet_type}{ref}>"
