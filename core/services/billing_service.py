import logging
from decimal import Decimal
from typing import Dict, Optional

from channels.db import database_sync_to_async
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.db.models import F

from api_keys.constants import BillingModeChoice
from billing.constants import (
    TransactionSourceChoice,
    TransactionTypeChoice,
    UserWalletPreferenceTypeChoice,
)
from billing.exceptions import PaymentRequiredError
from billing.models import LiteLLMSpend, Transaction, Wallet
from billing.wallet_router import (
    ResolvedBotWallet,
    load_bot_billing,
    resolve_active_wallet,
    resolve_active_wallet_for_bot,
)
from conversations.models import LLM, Message
from core.services.energy_service import compute_impact
from core.services.reference_pricing import reference_rates
from users.constants import AuthSourceChoice
from users.models import User
from workflows.models import WorkflowNode

logger = logging.getLogger(__name__)

# The size of call a wallet must be able to pay for before one starts.
TYPICAL_INPUT_TOKENS = 500
TYPICAL_OUTPUT_TOKENS = 1000


def cached_prompt_tokens(message_obj: Message) -> int:
    """Prompt tokens the provider served from cache, summed over the turn's rounds."""
    return sum(
        round_usage.get("cached_input_tokens") or 0
        for round_usage in message_obj.usage_details or []
    )


class BillingService:
    """Handles wallet balance checks and transaction processing."""

    @staticmethod
    def _compute_energy_impact(message_obj: Message) -> dict:
        """Compute energy impact for a message and return values as Decimals.

        Returns a dict with energy_wh, carbon_g, water_ml ready to set on
        Message or pass to Transaction.objects.create().
        Returns empty dict if computation is not applicable.
        """
        llm = message_obj.llm
        if not llm:
            return {}
        return BillingService._energy_fields(
            llm.provider, llm.identifier, message_obj.output_tokens
        )

    @staticmethod
    def _energy_fields(
        provider_name: Optional[str], model_name: str, output_tokens: int
    ) -> dict:
        if not model_name or not output_tokens:
            return {}

        try:
            impact = compute_impact(
                output_tokens=output_tokens,
                provider_name=provider_name,
                model_name=model_name,
            )
            if impact.energy_wh == 0.0:
                return {}

            return {
                "energy_wh": Decimal(str(round(impact.energy_wh, 6))),
                "carbon_g": Decimal(str(round(impact.carbon_g, 6))),
                "water_ml": Decimal(str(round(impact.water_ml, 6))),
            }
        except Exception as e:
            logger.warning("Energy impact computation failed: %s", e)
            return {}

    def can_pay_for(self, user: "User", llm: LLM) -> bool:
        """Whether the wallet that would answer a call to ``llm`` has credit for one."""
        wallet = resolve_active_wallet(user, requested_provider=llm.provider)
        if wallet.type != UserWalletPreferenceTypeChoice.DARE:
            return True
        typical_cost = self._calculate_estimated_cost(
            llm, TYPICAL_INPUT_TOKENS, TYPICAL_OUTPUT_TOKENS
        )
        return typical_cost <= self._credit(user)

    @staticmethod
    def _credit(user: "User") -> Decimal:
        """What the user can spend now. Read each time: a socket keeps its user for hours."""
        wallet, _ = Wallet.objects.get_or_create(
            user=user, defaults={"balance": Decimal("5.00")}
        )
        return max(wallet.balance, Decimal("0"))

    async def check_sufficient_credits(self, user: "User", llm: LLM) -> bool:
        """Async wrapper for ``can_pay_for``."""
        return await database_sync_to_async(self.can_pay_for)(user, llm)

    async def check_streaming_credit_usage(
        self, user: "User", llm: LLM, token_usage: Dict
    ) -> tuple:
        """Whether a running turn may go on; takes the remaining credit when it may not."""
        if token_usage.get("billing_mode") == BillingModeChoice.OWN_API:
            return True, None
        try:
            return await database_sync_to_async(self._charge_if_out_of_credit)(
                user, llm, token_usage
            )
        except Exception as e:
            logger.exception(
                f"Error checking streaming credits for user: {user.id}: {str(e)}"
            )
            return False, {
                "error": "credit_check_error",
                "message": "Error checking credits",
            }

    def _charge_if_out_of_credit(
        self, user: "User", llm: LLM, token_usage: Dict
    ) -> tuple:
        input_tokens = token_usage.get("input_tokens", 0)
        output_tokens = token_usage.get("output_tokens", 0)
        cost = self._turn_cost(llm, token_usage, input_tokens, output_tokens)
        credit = self._credit(user)
        if cost <= credit:
            return True, None
        if credit > 0:
            Transaction.objects.create(
                user=user,
                message="Partial LLM usage (streaming)",
                amount=credit,
                type=TransactionTypeChoice.DEBIT,
                source=TransactionSourceChoice.USAGE,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                billing_mode=BillingModeChoice.WALLET,
                platform=AuthSourceChoice.DARE,
            )
            logger.warning(f"Interrupted stream for user: {user.id}, out of credit")
        return False, {
            "error": "insufficient_balance",
            "message": "Insufficient balance to continue",
            "current_balance": "0",
            "required_amount": str(cost),
        }

    # ------------------------------------------------------------------
    # Bot-aware finalization (Phase 3 of the wallet refactor)
    # ------------------------------------------------------------------

    def _finalize_via_bot_router(
        self,
        message_obj: Message,
        cost: Decimal,
        llm: LLM,
        energy_data: dict,
        resolved: ResolvedBotWallet,
        billing_mode: str,
    ) -> None:
        """Create the Transaction for a bot-attributed call, given its payer
        and how the call was billed."""
        conversation = message_obj.conversation
        platform = conversation.source
        common_kwargs = dict(
            llm=llm,
            type=TransactionTypeChoice.DEBIT,
            source=TransactionSourceChoice.USAGE,
            input_tokens=message_obj.input_tokens,
            output_tokens=message_obj.output_tokens,
            cached_input_tokens=cached_prompt_tokens(message_obj),
            platform=platform,
            bot_id=conversation.bot_id,
            bot_owner=resolved.bot_owner,
            fallback_reason=resolved.fallback_reason,
            **energy_data,
        )
        message_text = f"Message {message_obj.id}: {message_obj.message[:100]}"

        if billing_mode == BillingModeChoice.OWN_API:
            # External billing — record at $0 with billing_mode=OWN_API. The
            # call has already been dispatched against the user's BYO key.
            Transaction.objects.create(
                user=resolved.payer_user,
                amount=Decimal("0.00"),
                message=f"{message_text} (BYO key — Cost: ${cost})",
                billing_mode=BillingModeChoice.OWN_API,
                **common_kwargs,
            )
            return

        # BOT_WALLET_DARE — debit a real DARE wallet (the chatter's, or the
        # bot owner's for anonymous public-bot traffic). Force platform=DARE
        # on the Transaction so Transaction.save() runs the atomic
        # select_for_update / F() debit against payer_user.wallet.
        common_kwargs["platform"] = AuthSourceChoice.DARE
        Transaction.objects.create(
            user=resolved.payer_user,
            amount=cost,
            message=message_text,
            billing_mode=BillingModeChoice.WALLET,
            **common_kwargs,
        )

    # ------------------------------------------------------------------

    @db_transaction.atomic
    def _record_litellm_transaction(
        self,
        message_obj: Message,
        reference_llm: Optional[LLM],
        bot_owner: Optional["User"] = None,
    ) -> Optional[Transaction]:
        """Emit a $0 Transaction row for a LiteLLM-routed message.

        DARE doesn't debit its own wallet for LiteLLM dispatch (the user
        pays their external proxy account directly), so ``amount=0`` —
        consistent with the existing OWN_API tracking-transaction pattern.
        The row exists for: per-call attribution (``litellm_key``), audit
        trail, and Recent Transactions visibility.

        We deliberately don't try to extract proxy-specific extras (cost,
        currency, CO2) from the response. Different proxies report
        different shapes; the only field every OpenAI-compatible endpoint
        returns reliably is the ``usage`` token block, which has already
        been stamped on ``message_obj`` by the caller.

        ``reference_llm`` is the DARE-side model this proxy identifier maps
        to, resolved by the caller because it also prices the message. Its
        rates give ``reference_amount``: what the call would have cost at
        DARE's prices. It exists so usage reporting isn't blank, and is never
        charged.
        """
        conversation = message_obj.conversation
        # Audit attribution lives on Message.litellm_key (the FK). The
        # human-facing transaction string carries only the key *label* (the
        # name the user gave the proxy, e.g. "testing server") — never the
        # internal UUID, which is meaningless to the user and would be a
        # surface for a key-id leak if scraped from the FE.
        key_label = getattr(message_obj.litellm_key, "label", None) or "LiteLLM proxy"
        reference_amount = (
            self._calculate_cost(
                reference_llm,
                message_obj.input_tokens,
                message_obj.output_tokens,
                cached_prompt_tokens(message_obj),
            )
            if reference_llm is not None
            else None
        )
        # A bot's LiteLLM model is sponsored by its owner: the call spends the
        # owner's allowance on the key, while the row stays with the chatter so
        # the owner's per-bot usage shows who used it. Anonymous chatters have
        # no user, so their rows belong to the owner, as for DARE-model bots.
        is_bot = conversation.bot_id is not None
        row_user = conversation.user or bot_owner
        if row_user is None:
            logger.error(
                "LiteLLM message %s in bot %s has no chatter or owner to record against",
                message_obj.id,
                conversation.bot_id,
            )
            return None
        if is_bot and bot_owner is None:
            logger.error(
                "Bot %s owner unavailable; LiteLLM spend for message %s not accrued",
                conversation.bot_id,
                message_obj.id,
            )
        return self._record_litellm_usage(
            user=row_user,
            spender=bot_owner if is_bot else conversation.user,
            litellm_key=message_obj.litellm_key,
            model_name=message_obj.litellm_model_name,
            input_tokens=message_obj.input_tokens,
            output_tokens=message_obj.output_tokens,
            cached_input_tokens=cached_prompt_tokens(message_obj),
            description=(
                f"Message {message_obj.id}: {message_obj.message[:80]} | "
                f"via {key_label} | "
                f"model={message_obj.litellm_model_name}"
            ),
            platform=conversation.source,
            reference_amount=reference_amount,
            bot_id=conversation.bot_id,
            bot_owner=bot_owner,
        )

    @staticmethod
    def _accumulate_litellm_spend(user: "User", litellm_key_id, amount) -> None:
        """Add one call to this user's running total for this key.

        Written here rather than summed on read: the wallet indicator renders
        on every page, and an aggregate over a growing transaction table would
        get slower for exactly the heaviest users. F() expressions keep
        concurrent turns from clobbering each other.
        """
        if amount is None or user is None:
            return

        spend, _created = LiteLLMSpend.objects.get_or_create(
            user=user,
            litellm_key_id=litellm_key_id,
        )
        LiteLLMSpend.objects.filter(pk=spend.pk).update(
            total_reference_amount=F("total_reference_amount") + amount,
            call_count=F("call_count") + 1,
        )

    def _record_litellm_usage(
        self,
        *,
        user: Optional["User"],
        litellm_key,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        description: str,
        platform: str,
        reference_amount,
        spender: Optional["User"],
        cached_input_tokens: int = 0,
        bot_id: Optional[int] = None,
        bot_owner: Optional["User"] = None,
    ) -> Transaction:
        """Persist one externally billed call without touching DARE credit.

        ``user`` owns the row; ``spender`` is whose allowance on the key the
        call counts against (``None`` records the row without accruing spend).
        """
        self._accumulate_litellm_spend(spender, litellm_key.pk, reference_amount)
        energy_data = self._energy_fields(None, model_name, output_tokens)
        return Transaction.objects.create(
            **energy_data,
            user=user,
            bot_id=bot_id,
            bot_owner=bot_owner,
            amount=Decimal("0.00"),
            reference_amount=reference_amount,
            llm=None,
            llm_name=model_name,
            type=TransactionTypeChoice.DEBIT,
            source=TransactionSourceChoice.USAGE,
            message=description,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            billing_mode=BillingModeChoice.LITELLM,
            platform=platform,
        )

    def finalize_ai_message(
        self, message_obj: Message, ai_response: str, token_usage: Dict
    ) -> Message:
        """
        Finalize AI message and handle billing.

        Routing strategy:
            - When the conversation has a ``bot_id``, always dispatch through
              ``wallet_router.resolve_active_wallet_for_bot``. For a DARE
              catalog model the chatter pays (their DARE wallet, or BYO key);
              for anonymous public-bot traffic the bot owner pays. LiteLLM
              models never reach this path: the owner's key sponsors them. The Transaction is stamped with
              ``bot_id`` + ``bot_owner`` for per-(user, bot) attribution.
            - Every other conversation is charged to its user's DARE wallet.

        A call the payer's own API key answered (``billing_mode`` in the usage)
        is recorded at $0 either way.

        Args:
            message_obj: Message object to finalize
            ai_response: AI response text
            token_usage: Dictionary with input_tokens, output_tokens, and optional cost
        """
        if not message_obj:
            return None

        try:
            message_obj.message = ai_response
            cost = Decimal("0.000000")

            if token_usage:
                message_obj.input_tokens = token_usage.get("input_tokens", 0)
                message_obj.output_tokens = token_usage.get("output_tokens", 0)

                # LiteLLM-routed dispatch: discriminated by Message.litellm_key
                # (set in conversation_service.create_message from the
                # LLMDescriptor). DARE never debits its own wallet for these
                # — the user pays the proxy externally — but we still emit a
                # Transaction row for attribution + Recent Transactions
                # visibility, and an EcoLogits energy estimate from the proxy model name.
                if message_obj.litellm_key_id is not None:
                    reference_llm = reference_rates(message_obj.litellm_model_name)
                    # Resolved before the transaction opens: it may call SB.
                    bot_owner = (
                        load_bot_billing(message_obj.conversation.bot_id)[1]
                        if message_obj.conversation.bot_id is not None
                        else None
                    )
                    txn = self._record_litellm_transaction(
                        message_obj, reference_llm, bot_owner
                    )
                    if txn is not None:
                        message_obj.energy_wh = txn.energy_wh
                        message_obj.carbon_g = txn.carbon_g
                        message_obj.water_ml = txn.water_ml
                    if reference_llm is not None:
                        message_obj.cost = self._calculate_cost(
                            reference_llm,
                            message_obj.input_tokens,
                            message_obj.output_tokens,
                            cached_prompt_tokens(message_obj),
                        )
                    message_obj.save()
                    return message_obj

                llm = message_obj.llm
                if llm:
                    cost = self._turn_cost(
                        llm,
                        token_usage,
                        message_obj.input_tokens,
                        message_obj.output_tokens,
                        cached_prompt_tokens(message_obj),
                    )
                    message_obj.cost = cost
                    logger.debug(
                        f"Input tokens: {message_obj.input_tokens}, Output tokens: {message_obj.output_tokens}, Cost: {cost}"
                    )

                    # Compute energy/environmental impact
                    energy_data = self._compute_energy_impact(message_obj)
                    if energy_data:
                        message_obj.energy_wh = energy_data["energy_wh"]
                        message_obj.carbon_g = energy_data["carbon_g"]
                        message_obj.water_ml = energy_data["water_ml"]

                    if cost > Decimal("0.00"):
                        conversation = message_obj.conversation
                        billing_mode = token_usage.get(
                            "billing_mode", BillingModeChoice.WALLET
                        )

                        # Socratic bot conversations always use the
                        # wallet router. The legacy user-wallet branch is only
                        # for non-bot DARE conversations.
                        if conversation.bot_id is not None:
                            resolved = resolve_active_wallet_for_bot(
                                conversation.bot_id,
                                conversation.user,
                                requested_provider=llm.provider,
                            )
                            if resolved is not None:
                                self._finalize_via_bot_router(
                                    message_obj,
                                    cost,
                                    llm,
                                    energy_data,
                                    resolved,
                                    billing_mode,
                                )
                                message_obj.save()
                                return message_obj
                            raise PaymentRequiredError(
                                "Unable to resolve Socratic bot wallet",
                                code="BOT_CONFIG_UNAVAILABLE",
                                details={"bot_id": conversation.bot_id},
                            )

                        own_key = billing_mode == BillingModeChoice.OWN_API
                        is_image = (
                            token_usage.get("cost")
                            and message_obj.input_tokens == 0
                            and message_obj.output_tokens == 0
                        )
                        label = (
                            f"Image Generation ({llm.name}): "
                            f"{message_obj.message[:50]} - ${cost}"
                            if is_image
                            else f"Message {message_obj.id}: {message_obj.message[:100]}"
                        )
                        payment = Transaction(
                            user=conversation.user,
                            amount=Decimal("0.00") if own_key else cost,
                            llm=llm,
                            type=TransactionTypeChoice.DEBIT,
                            source=TransactionSourceChoice.USAGE,
                            message=f"{label} (Own API Key)" if own_key else label,
                            input_tokens=message_obj.input_tokens,
                            output_tokens=message_obj.output_tokens,
                            cached_input_tokens=cached_prompt_tokens(message_obj),
                            billing_mode=(
                                BillingModeChoice.OWN_API
                                if own_key
                                else BillingModeChoice.WALLET
                            ),
                            # A chat without a bot is DARE's to charge, whatever its source.
                            platform=AuthSourceChoice.DARE,
                            **energy_data,
                        )
                        # The answer exists, so it is charged even past the balance.
                        payment.save(force_insert=True, allow_overdraft=True)
            message_obj.save()
            return message_obj
        except PaymentRequiredError:
            raise
        except ValidationError as e:
            logger.error(f"Validation error finalizing message: {str(e)}")
            raise
        except Exception as e:
            logger.exception(f"Error finalizing message: {str(e)}")
            raise ValidationError(
                {"error": "billing_error", "message": "Failed to process billing"}
            )

    def finalize_ai_message_no_billing(
        self, message_obj: Message, ai_response: str, token_usage: Dict
    ) -> tuple[Message, Decimal]:
        """
        Finalize AI message WITHOUT billing (for public bot conversations).

        Calculates cost and updates message with token usage, but does NOT:
        - Create transactions
        - Deduct from wallet
        - Check billing mode

        Used by PublicBotConsumer where bot budget is tracked separately.

        Args:
            message_obj: Message object to finalize
            ai_response: AI response text
            token_usage: Dictionary with input_tokens, output_tokens, and optional cost

        Returns:
            Tuple of (updated_message, calculated_cost)
        """
        if not message_obj:
            return None, Decimal("0")

        try:
            message_obj.message = ai_response
            cost = Decimal("0.000000")

            if token_usage:
                message_obj.input_tokens = token_usage.get("input_tokens", 0)
                message_obj.output_tokens = token_usage.get("output_tokens", 0)
                llm = message_obj.llm

                if llm:
                    cost = self._turn_cost(
                        llm,
                        token_usage,
                        message_obj.input_tokens,
                        message_obj.output_tokens,
                        cached_prompt_tokens(message_obj),
                    )

                    message_obj.cost = cost
                    logger.debug(
                        f"Public bot message - Input tokens: {message_obj.input_tokens}, "
                        f"Output tokens: {message_obj.output_tokens}, Cost: {cost}"
                    )

                    # Compute energy/environmental impact
                    energy_data = self._compute_energy_impact(message_obj)
                    if energy_data:
                        message_obj.energy_wh = energy_data["energy_wh"]
                        message_obj.carbon_g = energy_data["carbon_g"]
                        message_obj.water_ml = energy_data["water_ml"]

            message_obj.save()
            return message_obj, cost

        except Exception as e:
            logger.exception(f"Error finalizing message (no billing): {str(e)}")
            raise ValidationError(
                {"error": "finalization_error", "message": "Failed to finalize message"}
            )

    def process_workflow_billing(
        self, user: "User", llm: LLM, token_usage: Dict, node: WorkflowNode
    ) -> None:
        """Charge a workflow node that has already run, even past the balance."""
        input_tokens = token_usage.get("input_tokens") or 0
        output_tokens = token_usage.get("output_tokens") or 0
        cost = self._calculate_cost(llm, input_tokens, output_tokens)
        if cost <= 0:
            return
        label = getattr(node.data_object, "label", None)
        workflow = node.workflow
        payment = Transaction(
            user=user,
            message=(
                f"Workflow {workflow.id} : Title - {workflow.title} | "
                f"{f'Node {label}' if label else 'Routing Node'} "
            ),
            amount=cost,
            llm=llm,
            type=TransactionTypeChoice.DEBIT,
            source=TransactionSourceChoice.USAGE,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            billing_mode=token_usage.get("billing_mode", BillingModeChoice.WALLET),
            platform=AuthSourceChoice.DARE,
        )
        payment.save(force_insert=True, allow_overdraft=True)

    def _calculate_estimated_cost(
        self,
        llm: LLM,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal:
        """Price a call; cached prompt tokens use the model's cached rate when set."""
        per_million = Decimal("1000000")
        input_rate = llm.input_token_rate_per_million / per_million
        output_rate = llm.output_token_rate_per_million / per_million
        cached_rate = (
            llm.cached_input_token_rate_per_million / per_million
            if llm.cached_input_token_rate_per_million is not None
            else input_rate
        )
        return (
            Decimal(input_tokens - cached_input_tokens) * input_rate
            + Decimal(cached_input_tokens) * cached_rate
            + Decimal(output_tokens) * output_rate
        )

    def _turn_cost(
        self,
        llm: LLM,
        token_usage: Dict,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal:
        """A turn's charge: a quoted cost (image generation) or its tokens,
        plus any code sandbox containers it ran."""
        if "cost" in token_usage:
            cost = Decimal(str(token_usage["cost"]))
        else:
            cost = self._calculate_cost(
                llm, input_tokens, output_tokens, cached_input_tokens
            )
        return cost + Decimal(str(token_usage.get("sandbox_fee") or 0))

    def _calculate_cost(
        self,
        llm: LLM,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal:
        """Calculate actual cost based on token usage."""
        return self._calculate_estimated_cost(
            llm, input_tokens, output_tokens, cached_input_tokens
        )

    def record_service_usage(
        self,
        user: "User",
        llm: LLM,
        input_tokens: int,
        output_tokens: int,
        description: str,
        platform: str = AuthSourceChoice.DARE,
        *,
        allow_overdraft: bool = False,
    ) -> Transaction:
        """Record a completed call; document vision may settle in-flight overspend."""
        cost = self._calculate_cost(llm, input_tokens, output_tokens)

        payment = Transaction(
            user=user,
            amount=cost,
            llm=llm,
            type=TransactionTypeChoice.DEBIT,
            source=TransactionSourceChoice.USAGE,
            message=description,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            billing_mode=BillingModeChoice.WALLET,
            platform=platform,
        )
        payment.save(force_insert=True, allow_overdraft=allow_overdraft)
        return payment

    def record_byo_service_usage(
        self,
        user: "User",
        llm: LLM,
        input_tokens: int,
        output_tokens: int,
        description: str,
        platform: str = AuthSourceChoice.DARE,
    ) -> Transaction:
        """Record one background call paid directly through a user's API key."""
        return Transaction.objects.create(
            user=user,
            amount=Decimal("0"),
            llm=llm,
            type=TransactionTypeChoice.DEBIT,
            source=TransactionSourceChoice.USAGE,
            message=description,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            billing_mode=BillingModeChoice.OWN_API,
            platform=platform,
        )

    @db_transaction.atomic
    def record_litellm_service_usage(
        self,
        *,
        user: "User",
        litellm_key,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        description: str,
        platform: str = AuthSourceChoice.DARE,
    ) -> Transaction:
        """Record an auxiliary call paid through a user's LiteLLM proxy.

        The synthetic dispatch model is intentionally never persisted as an
        ``LLM`` foreign key. Reference pricing remains reporting-only and the
        user's DARE wallet is not debited.
        """
        rates = reference_rates(model_name)
        reference_amount = (
            self._calculate_cost(rates, input_tokens, output_tokens)
            if rates is not None
            else None
        )
        return self._record_litellm_usage(
            user=user,
            spender=user,
            litellm_key=litellm_key,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            description=description,
            platform=platform,
            reference_amount=reference_amount,
        )
