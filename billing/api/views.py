import uuid
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from api_keys.constants import BillingModeChoice
from api_keys.models import UserProviderAPIKey
from billing import litellm_key_service
from billing.api.serializers import (
    ActiveWalletRefSerializer,
    AllocateSerializer,
    EffectivePolicySerializer,
    FundBudgetSerializer,
    GatewayKeyUpdateSerializer,
    GroupWalletReadSerializer,
    GroupWalletWriteSerializer,
    LiteLLMKeyCreateSerializer,
    LiteLLMKeyDependentsSerializer,
    LiteLLMKeyReadSerializer,
    LiteLLMKeyUpdateSerializer,
    LiteLLMTestRequestSerializer,
    LiteLLMTestResponseSerializer,
    MemberRowSerializer,
    OwnedGroupSerializer,
    SetActiveWalletRequestSerializer,
    SystemRefillPolicySerializer,
    TransactionHistoryQuerySerializer,
    TransactionSerializer,
    UpsertUserOverrideSerializer,
    UserRefillOverrideSerializer,
    WalletSerializer,
    WalletsListResponseSerializer,
)
from billing.constants import (
    ALL_PLATFORMS,
    LiteLLMKeySourceChoice,
    TransactionTypeChoice,
    UserWalletPreferenceTypeChoice,
)
from billing.group_wallet_service import (
    AllocateToMemberRequest,
    FundGroupBudgetRequest,
    GroupWalletService,
    UpdateGroupPolicyRequest,
    UpsertUserOverrideRequest,
)
from billing.litellm_key_service import (
    BackgroundModelNotServed,
    LiteLLMKeyDependencyError,
)
from billing.litellm_model_policy import recommend_background_models
from billing.litellm_probe import probe_litellm_connection
from billing.models import (
    GroupWallet,
    LiteLLMKey,
    LiteLLMSpend,
    SystemRefillPolicy,
    Transaction,
    UserRefillOverride,
    UserWalletPreference,
    Wallet,
    format_usd,
)
from billing.services import (
    MEMBER_SPEND_PREFETCH,
    TransactionExportService,
    TransactionHistoryQuery,
    TransactionHistoryService,
    WalletService,
)
from common.pagination import CustomPageNumberPagination
from common.permissions import IsSuperAdmin
from conversations.constants import Provider
from conversations.models import Message
from core.services.energy_service import compute_relatable_stats
from feature_flags.services import is_flag_enabled_for_user
from users.models import User
from users.utils import detect_platform_from_request


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _validation_response(exc: ValidationError):
    detail = getattr(exc, "message_dict", None) or {"detail": exc.messages}
    return Response(detail, status=status.HTTP_400_BAD_REQUEST)


# Rows with no ``llm`` (a deleted model, or a proxy dispatch) are labelled by
# the name kept on the row. Ones with no name at all still count toward the
# total, under one heading, so the chart never disagrees with it.
UNKNOWN_MODEL_LABEL = "Unknown model"
UNKNOWN_MODEL_PROVIDER = "unknown"


def _model_stat_row(
    *,
    llm_id,
    name,
    identifier,
    provider,
    cost,
    is_estimated,
    input_tokens,
    output_tokens,
    transaction_count,
):
    """One model's row in the per-model token and cost breakdown.

    ``is_estimated`` marks a cost DARE never charged — a proxy-routed call
    priced from the reference registry — so the UI can label it instead of
    presenting it alongside wallet spend as the same kind of number.
    """
    input_tokens = input_tokens or 0
    output_tokens = output_tokens or 0
    # A None cost means every call in this group was unpriced — the registry
    # carries no rate for the model. Rendering that as $0.00 would claim the
    # calls were free, so it stays visibly absent instead.
    unpriced = cost is None
    cost = cost or 0
    return {
        "llm_id": llm_id,
        "llm_name": name,
        "llm_identifier": identifier,
        "llm_provider": provider,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "total_cost": "—" if unpriced else (f"${cost:.6f}" if cost else "$0.00"),
        "total_cost_decimal": cost,
        "is_estimated": is_estimated,
        "transaction_count": transaction_count,
    }


def _transaction_history_query(request) -> TransactionHistoryQuery:
    params = TransactionHistoryQuerySerializer(data=request.query_params)
    params.is_valid(raise_exception=True)
    data = params.validated_data
    # Without an explicit platform, callers see the platform they signed in on;
    # the SocraticBots backend relies on this.
    platform = data.get("platform") or detect_platform_from_request(request)
    return TransactionHistoryQuery(
        platform=None if platform == ALL_PLATFORMS else platform,
        billing_mode=data.get("billing_mode"),
        model=data.get("model"),
        created_after=data.get("created_after"),
        created_before=data.get("created_before"),
    )


class BillingViewSet(viewsets.ViewSet):
    """
    ViewSet for billing-related operations.
    """

    permission_classes = [IsAuthenticated]
    pagination_class = CustomPageNumberPagination

    @action(detail=False, methods=["get"])
    def wallet(self, request):
        """
        Get the wallet details for the authenticated user.
        """
        wallet = request.user.wallet
        serializer = WalletSerializer(wallet)
        return Response(serializer.data)

    @action(detail=False, methods=["get"], url_path="effective-policy")
    def effective_policy(self, request):
        """Return the caller's resolved refill policy (amount + period + sources)."""
        policy = WalletService.get_effective_refill_policy(request.user)
        return Response(EffectivePolicySerializer(policy).data)

    @action(detail=False, methods=["get"])
    def transactions(self, request):
        """
        List the caller's transactions, newest first, filtered by
        TransactionHistoryQuerySerializer. Adds `summary` (counts per billing
        mode) and `models` (model names on the platform) for the filter UI.
        """
        query = _transaction_history_query(request)
        page = self.paginate_queryset(
            TransactionHistoryService.transactions(request.user, query)
        )
        response = self.get_paginated_response(
            TransactionSerializer(page, many=True).data
        )
        response.data["summary"] = TransactionHistoryService.summary(
            request.user, query
        )
        response.data["models"] = TransactionHistoryService.models(request.user, query)
        return response

    @action(detail=False, methods=["get"], url_path="transactions/export")
    def export_transactions(self, request):
        """Every transaction matching the list filters, as CSV."""
        query = _transaction_history_query(request)
        return TransactionExportService.export_to_csv(
            TransactionHistoryService.transactions(request.user, query)
        )

    @action(detail=False, methods=["get"])
    def model_stats(self, request):
        """Per-model token and cost totals behind the dashboard's token cards.

        Two groupings, deliberately kept apart. DARE-billed rows group by the
        ``llm`` foreign key, so a model renamed after the fact still reports as
        a single row; once a model is deleted they fall back to the name the
        transaction kept. Proxy-routed rows have no such row to point at, so they
        group by the identifier the gateway served; their cost comes from the
        reference registry and was never charged, which ``is_estimated`` says
        out loud rather than letting it read as spend.
        """
        platform = detect_platform_from_request(request)
        base_qs = Transaction.objects.filter(
            user=request.user,
            type=TransactionTypeChoice.DEBIT,
            platform=platform,
        )

        token_sums = {
            "input_tokens": Sum("input_tokens"),
            "output_tokens": Sum("output_tokens"),
            "transaction_count": Count("id"),
        }

        models_billing_stats = [
            _model_stat_row(
                llm_id=stat["llm__id"],
                name=stat["llm__name"],
                identifier=stat["llm__identifier"],
                provider=stat["llm__provider"],
                cost=stat["total_cost"],
                is_estimated=False,
                input_tokens=stat["input_tokens"],
                output_tokens=stat["output_tokens"],
                transaction_count=stat["transaction_count"],
            )
            for stat in base_qs.filter(llm__isnull=False)
            .values("llm__id", "llm__name", "llm__identifier", "llm__provider")
            .annotate(total_cost=Sum("amount"), **token_sums)
        ]

        models_billing_stats += [
            _model_stat_row(
                llm_id=None,
                name=stat["llm_name"],
                identifier=stat["llm_name"],
                provider=Provider.CUSTOM.value,
                cost=stat["total_reference"],
                is_estimated=True,
                input_tokens=stat["input_tokens"],
                output_tokens=stat["output_tokens"],
                transaction_count=stat["transaction_count"],
            )
            for stat in base_qs.filter(billing_mode=BillingModeChoice.LITELLM)
            .values("llm_name")
            .annotate(total_reference=Sum("reference_amount"), **token_sums)
        ]

        models_billing_stats += [
            _model_stat_row(
                llm_id=None,
                name=stat["llm_name"] or UNKNOWN_MODEL_LABEL,
                identifier=stat["llm_name"] or UNKNOWN_MODEL_LABEL,
                provider=UNKNOWN_MODEL_PROVIDER,
                cost=stat["total_cost"],
                is_estimated=False,
                input_tokens=stat["input_tokens"],
                output_tokens=stat["output_tokens"],
                transaction_count=stat["transaction_count"],
            )
            for stat in base_qs.filter(llm__isnull=True)
            .exclude(billing_mode=BillingModeChoice.LITELLM)
            .values("llm_name")
            .annotate(total_cost=Sum("amount"), **token_sums)
        ]

        models_billing_stats.sort(
            key=lambda row: row["total_cost_decimal"], reverse=True
        )

        # Summed from the rows above rather than re-queried, so the totals can
        # never disagree with the breakdown the user is looking at.
        charged = sum(
            row["total_cost_decimal"]
            for row in models_billing_stats
            if not row["is_estimated"]
        )
        estimated = sum(
            row["total_cost_decimal"]
            for row in models_billing_stats
            if row["is_estimated"]
        )
        total_input_tokens = sum(row["input_tokens"] for row in models_billing_stats)
        total_output_tokens = sum(row["output_tokens"] for row in models_billing_stats)

        return Response(
            {
                "models_billing_stats": models_billing_stats,
                "overall_stats": {
                    "total_cost": f"${charged:.6f}" if charged else "$0.00",
                    "total_cost_decimal": charged,
                    "estimated_cost": f"${estimated:.6f}" if estimated else "$0.00",
                    "estimated_cost_decimal": estimated,
                    "total_input_tokens": total_input_tokens,
                    "total_output_tokens": total_output_tokens,
                    "total_tokens": total_input_tokens + total_output_tokens,
                    "total_transactions": sum(
                        row["transaction_count"] for row in models_billing_stats
                    ),
                },
            }
        )

    @action(detail=False, methods=["get"], url_path="energy-stats")
    def energy_stats(self, request):
        platform = detect_platform_from_request(request)
        period = request.query_params.get("period", "all")

        base_qs = Message.active_objects.filter(
            conversation__user=request.user,
            conversation__source=platform,
            energy_wh__isnull=False,
            energy_wh__gt=0,
        )

        if period != "all":
            days_map = {"7d": 7, "30d": 30, "90d": 90}
            days = days_map.get(period, 0)
            if days:
                cutoff = timezone.now() - timezone.timedelta(days=days)
                base_qs = base_qs.filter(created_at__gte=cutoff)

        totals = base_qs.aggregate(
            total_energy_wh=Sum("energy_wh"),
            total_carbon_g=Sum("carbon_g"),
            total_water_ml=Sum("water_ml"),
            message_count=Count("id"),
        )

        total_energy = float(totals["total_energy_wh"] or 0)
        total_carbon = float(totals["total_carbon_g"] or 0)
        total_water = float(totals["total_water_ml"] or 0)
        message_count = totals["message_count"] or 0

        relatable = compute_relatable_stats(total_energy)

        per_model = (
            base_qs.values(
                "llm__id",
                "llm__name",
                "llm__identifier",
                "llm__provider",
                "llm_name",
                "litellm_model_name",
            )
            .annotate(
                energy_wh_sum=Sum("energy_wh"),
                carbon_g_sum=Sum("carbon_g"),
                water_ml_sum=Sum("water_ml"),
                message_count=Count("id"),
            )
            .order_by("-energy_wh_sum")
        )

        models_breakdown = []
        for row in per_model:
            if row["llm__id"] is not None:
                name = row["llm__name"]
                identifier = row["llm__identifier"]
                provider = row["llm__provider"]
            elif row["litellm_model_name"]:
                name = identifier = row["litellm_model_name"]
                provider = Provider.CUSTOM.value
            else:
                name = identifier = row["llm_name"] or UNKNOWN_MODEL_LABEL
                provider = UNKNOWN_MODEL_PROVIDER
            models_breakdown.append(
                {
                    "llmId": row["llm__id"],
                    "llmName": name,
                    "llmIdentifier": identifier,
                    "llmProvider": provider,
                    "energyWh": float(row["energy_wh_sum"] or 0),
                    "carbonG": float(row["carbon_g_sum"] or 0),
                    "waterMl": float(row["water_ml_sum"] or 0),
                    "messageCount": row["message_count"],
                }
            )

        return Response(
            {
                "overallStats": {
                    "totalEnergyWh": round(total_energy, 4),
                    "totalCarbonG": round(total_carbon, 4),
                    "totalWaterMl": round(total_water, 4),
                    "messageCount": message_count,
                },
                "relatableStats": {
                    "phoneBatteryPct": round(relatable.phone_battery_pct, 4),
                    "googleSearchesEquiv": round(relatable.google_searches_equiv, 2),
                    "ledBulbSeconds": round(relatable.led_bulb_seconds, 2),
                    "netflixSeconds": round(relatable.netflix_seconds, 2),
                    "evMeters": round(relatable.ev_meters, 2),
                    "fridgeSeconds": round(relatable.fridge_seconds, 2),
                    "humanThinkingSeconds": round(relatable.human_thinking_seconds, 2),
                },
                "modelsBreakdown": models_breakdown,
                "period": period,
            }
        )

    @action(detail=False, methods=["get"], url_path="litellm-stats")
    def litellm_stats(self, request):
        """Usage and reference spend through the user's LiteLLM proxy keys.

        Reported on its own rather than folded into the wallet figures: these
        calls are paid for on the user's proxy account, so their dollars are a
        different quantity from wallet spend and adding the two would produce a
        number that describes nothing.

        Per-model totals aggregate over Transaction. That is a scan, which the
        wallet chip deliberately avoids by reading the ``LiteLLMSpend`` counter
        instead — but the chip renders on every page and this endpoint is
        opened on purpose, so the trade is the other way round here. The
        counter cannot answer "which models", only "how much".
        """
        platform = detect_platform_from_request(request)
        base_qs = Transaction.objects.filter(
            user=request.user,
            type=TransactionTypeChoice.DEBIT,
            billing_mode=BillingModeChoice.LITELLM,
            platform=platform,
        )

        models_breakdown = []
        for stat in (
            base_qs.values("llm_name")
            .annotate(
                input_tokens=Sum("input_tokens"),
                output_tokens=Sum("output_tokens"),
                reference_cost=Sum("reference_amount"),
                call_count=Count("id"),
                unpriced_calls=Count("id", filter=Q(reference_amount__isnull=True)),
            )
            .order_by("-call_count")
        ):
            input_tokens = stat["input_tokens"] or 0
            output_tokens = stat["output_tokens"] or 0
            reference_cost = stat["reference_cost"] or Decimal("0")
            models_breakdown.append(
                {
                    "modelName": stat["llm_name"],
                    "inputTokens": input_tokens,
                    "outputTokens": output_tokens,
                    "totalTokens": input_tokens + output_tokens,
                    "callCount": stat["call_count"],
                    "referenceCost": str(reference_cost),
                    "referenceCostDisplay": format_usd(reference_cost),
                    "unpricedCalls": stat["unpriced_calls"],
                }
            )

        total_input_tokens = sum(row["inputTokens"] for row in models_breakdown)
        total_output_tokens = sum(row["outputTokens"] for row in models_breakdown)
        total_reference_cost = sum(
            (Decimal(row["referenceCost"]) for row in models_breakdown), Decimal("0")
        )

        # Per-key totals come from the counter, which has no platform column —
        # it is incremented once per call wherever the call came from. Labelled
        # as all-time in the UI so it is not read as a per-platform figure.
        keys_breakdown = [
            {
                "keyId": str(spend.litellm_key_id),
                "label": spend.litellm_key.label,
                "source": spend.litellm_key.source,
                "groupName": (
                    spend.litellm_key.source_group.access_code
                    if spend.litellm_key.source_group_id
                    else None
                ),
                "callCount": spend.call_count,
                "referenceCost": str(spend.total_reference_amount),
                "referenceCostDisplay": format_usd(spend.total_reference_amount),
            }
            for spend in LiteLLMSpend.objects.filter(user=request.user)
            .select_related("litellm_key", "litellm_key__source_group")
            .order_by("-total_reference_amount")
        ]

        return Response(
            {
                "overallStats": {
                    "totalCalls": sum(row["callCount"] for row in models_breakdown),
                    "totalInputTokens": total_input_tokens,
                    "totalOutputTokens": total_output_tokens,
                    "totalTokens": total_input_tokens + total_output_tokens,
                    "totalReferenceCost": str(total_reference_cost),
                    "totalReferenceCostDisplay": format_usd(total_reference_cost),
                    # Calls the price registry had no entry for. Reported
                    # instead of quietly counted as $0, so a registry gap reads
                    # as a gap rather than as a free call.
                    "unpricedCalls": sum(
                        row["unpricedCalls"] for row in models_breakdown
                    ),
                    "modelCount": len(models_breakdown),
                },
                "modelsBreakdown": models_breakdown,
                "keysBreakdown": keys_breakdown,
            }
        )

    @action(detail=False, methods=["get"], url_path=r"bots/(?P<bot_id>[^/.]+)/usage")
    def bot_usage(self, request, bot_id=None):
        """
        Per-bot usage breakdown for the bot owner.

        Owner-only: only returns rows the caller is the bot owner of (matched
        by ``Transaction.bot_owner_id == request.user.id``). Anonymous-call
        rows are bucketed by a hash of the conversation's ``anonymous_session_id``
        so the dashboard can distinguish individual sessions without exposing
        the raw id.

        ``totalCost`` is what chatters paid from DARE wallets; ``sponsoredCost``
        is the owner's LiteLLM spend on the bot, at DARE's reference rates.

        Query params:
            group_by: ``user`` (default) | ``date``
            period: ``7d`` | ``30d`` | ``90d`` | ``all`` (default)
        """
        try:
            bot_pk = int(bot_id)
        except (TypeError, ValueError):
            return Response(
                {"detail": "invalid bot_id"}, status=status.HTTP_400_BAD_REQUEST
            )

        base_qs = Transaction.objects.filter(
            bot_id=bot_pk,
            bot_owner=request.user,
            type=TransactionTypeChoice.DEBIT,
        )

        period = request.query_params.get("period", "all")
        if period != "all":
            days = {"7d": 7, "30d": 30, "90d": 90}.get(period)
            if days:
                cutoff = timezone.now() - timezone.timedelta(days=days)
                base_qs = base_qs.filter(created_at__gte=cutoff)

        totals = base_qs.aggregate(
            total_cost=Sum("amount"),
            sponsored_cost=Sum(
                "reference_amount", filter=Q(billing_mode=BillingModeChoice.LITELLM)
            ),
            total_input=Sum("input_tokens"),
            total_output=Sum("output_tokens"),
            message_count=Count("id"),
        )

        # Per data-schema-contract: separate named fields per shape, never a
        # polymorphic `breakdown` field. The FE narrows by reading `groupBy`
        # and then accesses the matching named field directly.
        group_by = request.query_params.get("group_by", "user")
        user_breakdown = None
        date_breakdown = None
        if group_by == "user":
            rows = (
                base_qs.values("user__id", "user__email")
                .annotate(
                    total_cost=Sum("amount"),
                    sponsored_cost=Sum(
                        "reference_amount",
                        filter=Q(billing_mode=BillingModeChoice.LITELLM),
                    ),
                    input_tokens=Sum("input_tokens"),
                    output_tokens=Sum("output_tokens"),
                    message_count=Count("id"),
                )
                .order_by("-total_cost", "-sponsored_cost")
            )
            user_breakdown = [
                {
                    "userId": row["user__id"],
                    "userEmail": row["user__email"] or "anonymous",
                    "totalCost": str(row["total_cost"] or 0),
                    "sponsoredCost": str(row["sponsored_cost"] or 0),
                    "inputTokens": row["input_tokens"] or 0,
                    "outputTokens": row["output_tokens"] or 0,
                    "messageCount": row["message_count"],
                }
                for row in rows
            ]
        elif group_by == "date":
            rows = (
                base_qs.annotate(date=TruncDate("created_at"))
                .values("date")
                .annotate(
                    total_cost=Sum("amount"),
                    sponsored_cost=Sum(
                        "reference_amount",
                        filter=Q(billing_mode=BillingModeChoice.LITELLM),
                    ),
                    message_count=Count("id"),
                )
                .order_by("date")
            )
            date_breakdown = [
                {
                    "date": row["date"].isoformat() if row["date"] else None,
                    "totalCost": str(row["total_cost"] or 0),
                    "sponsoredCost": str(row["sponsored_cost"] or 0),
                    "messageCount": row["message_count"],
                }
                for row in rows
            ]
        else:
            return Response(
                {"detail": "group_by must be 'user' or 'date'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "botId": bot_pk,
                "period": period,
                "groupBy": group_by,
                "totals": {
                    "totalCost": str(totals["total_cost"] or 0),
                    "sponsoredCost": str(totals["sponsored_cost"] or 0),
                    "totalInputTokens": totals["total_input"] or 0,
                    "totalOutputTokens": totals["total_output"] or 0,
                    "messageCount": totals["message_count"] or 0,
                },
                "userBreakdown": user_breakdown,
                "dateBreakdown": date_breakdown,
            }
        )

    @action(
        detail=True, methods=["get"], url_path="transactions/(?P<transaction_id>[^/.]+)"
    )
    def transaction_detail(self, request, pk=None, transaction_id=None):
        platform = detect_platform_from_request(request)

        try:
            transaction = Transaction.objects.get(
                id=transaction_id, user=request.user, platform=platform
            )
            serializer = TransactionSerializer(transaction)
            return Response(serializer.data)
        except Transaction.DoesNotExist:
            return Response(
                {"detail": "Transaction not found."}, status=status.HTTP_404_NOT_FOUND
            )

    @action(
        detail=False,
        methods=["put", "delete"],
        permission_classes=[IsAuthenticated, IsSuperAdmin],
        url_path=r"users/(?P<user_id>[^/.]+)/refill-override",
    )
    def admin_user_refill_override(self, request, user_id=None):
        """
        Admin endpoint to upsert or clear a per-user refill override.
        Scope: platform-wide (any user, any group).
        """
        try:
            target = User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return Response(
                {"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND
            )

        if request.method.lower() == "delete":
            UserRefillOverride.objects.filter(user=target).delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        serializer = UpsertUserOverrideSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            override = GroupWalletService.upsert_user_override(
                UpsertUserOverrideRequest(
                    owner_or_admin=request.user,
                    target_user_id=target.id,
                    refill_amount=data.get("refill_amount"),
                    refill_period_days=data.get("refill_period_days"),
                    refill_cap=data.get("refill_cap"),
                    litellm_cap=data.get("litellm_cap"),
                    reason=data.get("reason", ""),
                    clear_amount=data["clear_amount"],
                    clear_period=data["clear_period"],
                    clear_refill_cap=data["clear_refill_cap"],
                    clear_litellm_cap=data["clear_litellm_cap"],
                )
            )
        except ValidationError as exc:
            return _validation_response(exc)
        if override is None:
            return Response(None)
        return Response(UserRefillOverrideSerializer(override).data)

    def paginate_queryset(self, queryset):
        if not hasattr(self, "paginator"):
            self.paginator = self.pagination_class()
        return self.paginator.paginate_queryset(queryset, self.request, view=self)

    def get_paginated_response(self, data):
        assert hasattr(self, "paginator")
        return self.paginator.get_paginated_response(data)

    # ===== Multi-wallet endpoints =========================================

    @action(detail=False, methods=["get"], url_path="wallets")
    def wallets(self, request):
        """
        Unified list of every wallet the caller can route through:
        - DARE Wallet (always present)
        - BYO keys (gated by the unified ``enable_byok`` feature flag)
        - LiteLLM keys (user-self-served + admin-issued individual + cohort)

        Response shape uses `kind`/`type` discriminators with type-specific
        named fields per the data-schema-contract rule (no wire-level unions).
        """
        user = request.user
        pref = UserWalletPreference.get_or_create_for(user)
        byo_enabled = is_flag_enabled_for_user(user, "enable_byok")
        litellm_enabled = is_flag_enabled_for_user(user, "enable_litellm_wallet")

        wallets_list = []

        # DARE wallet — always present, always default
        try:
            dare_wallet = user.wallet
        except Wallet.DoesNotExist:
            dare_wallet = None

        wallets_list.append(
            {
                "type": UserWalletPreferenceTypeChoice.DARE,
                "ref_id": None,
                "label": "DARE Wallet",
                "is_default": True,
                "is_active": pref.active_wallet_type
                == UserWalletPreferenceTypeChoice.DARE,
                "status": {
                    "kind": "BALANCE",
                    "balance": str(dare_wallet.balance) if dare_wallet else "0.00",
                    "ceiling": str(WalletService.get_effective_refill_policy(user).cap),
                    "last_refill_at": (
                        dare_wallet.last_refill_at if dare_wallet else None
                    ),
                },
            }
        )

        # BYO is a single *collective* wallet: one row per user, regardless of
        # how many provider keys they've configured. When this wallet is
        # active, the router picks whichever BYO key matches the requested
        # provider at dispatch time. The `provider` field becomes a comma-
        # joined summary of configured providers so the UI can show a chip
        # like "OpenAI, Claude" without requiring an extra fetch.
        if byo_enabled:
            byo_qs = (
                UserProviderAPIKey.active_objects.filter(user=user)
                .exclude(api_key__isnull=True)
                .exclude(api_key="")
            )
            configured_providers = list(byo_qs.values_list("provider", flat=True))
            if configured_providers:
                wallets_list.append(
                    {
                        "type": UserWalletPreferenceTypeChoice.BYO,
                        "ref_id": None,
                        "label": "BYO Wallet",
                        "provider": ", ".join(sorted(configured_providers)),
                        "is_default": False,
                        "is_active": (
                            pref.active_wallet_type
                            == UserWalletPreferenceTypeChoice.BYO
                        ),
                        "status": {"kind": "EXTERNAL"},
                    }
                )

        # LiteLLM keys — visible-for-user already filters expiry + group membership
        # and select_related's source_group for the cohort name (no N+1). The
        # enable_litellm_wallet flag suppresses the entire bucket — admins can
        # turn off this wallet type per group/user without revoking the keys.
        litellm_qs = (
            LiteLLMKey.visible_for_user(user)
            if litellm_enabled
            else LiteLLMKey.objects.none()
        )
        # One indexed read covering every key the user can see, rather than an
        # aggregate over Transaction per wallet row.
        spend_by_key = {
            str(row.litellm_key_id): row.total_reference_amount
            for row in LiteLLMSpend.objects.filter(user=user)
        }
        # A group key carries the user's limit on that group: their own, or
        # the one whose assessment they are sitting.
        spend_limits = {}
        for key in litellm_qs:
            group = key.source_group
            group_name = group.access_code if group else None
            if group is not None and group.pk not in spend_limits:
                spend_limits[group.pk] = WalletService.get_litellm_spend_limit(
                    user, group
                )
            wallets_list.append(
                {
                    "type": UserWalletPreferenceTypeChoice.LITELLM,
                    "ref_id": str(key.pk),
                    "label": key.label,
                    "source": key.source,
                    "group_name": group_name,
                    "background_model": key.background_model,
                    "expires_at": key.expires_at,
                    "base_url": key.base_url,
                    "is_default": False,
                    "is_active": (
                        pref.active_wallet_type
                        == UserWalletPreferenceTypeChoice.LITELLM
                        and pref.active_wallet_ref_id == str(key.pk)
                    ),
                    "status": {
                        "kind": "EXTERNAL",
                        "spend": str(
                            spend_by_key.get(str(key.pk), Decimal("0.000000"))
                        ),
                        "spend_limit": spend_limits.get(key.source_group_id),
                    },
                }
            )

        body = {
            "active_wallet": {
                "type": pref.active_wallet_type,
                "ref_id": pref.active_wallet_ref_id,
            },
            "wallets": wallets_list,
            "byo_enabled": byo_enabled,
            "litellm_enabled": litellm_enabled,
        }
        # Use serializer purely for shape validation / camelCase rendering.
        return Response(WalletsListResponseSerializer(body).data)

    @action(detail=False, methods=["put"], url_path="wallets/active")
    def set_active_wallet(self, request):
        """
        Body: { "type": "DARE"|"BYO"|"LITELLM", "refId": "..." | null }

        Validates: ref must exist, must belong to the caller, must be
        non-expired (LiteLLM), and the BYO flag must be on (BYO).
        UserWalletPreference.full_clean() enforces the same invariants on save.
        """
        serializer = SetActiveWalletRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        wallet_type = serializer.validated_data["type"]
        ref_id = serializer.validated_data.get("ref_id") or None

        pref = UserWalletPreference.get_or_create_for(request.user)

        if wallet_type == UserWalletPreferenceTypeChoice.DARE:
            pref.active_wallet_type = UserWalletPreferenceTypeChoice.DARE
            pref.active_wallet_ref_id = None
        elif wallet_type == UserWalletPreferenceTypeChoice.BYO:
            if not is_flag_enabled_for_user(request.user, "enable_byok"):
                return Response(
                    {
                        "code": "BYO_DISABLED",
                        "message": _("BYO wallet type is currently disabled."),
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            # Collective BYO: ref_id None means "use whatever BYO key matches
            # the requested provider at dispatch time". We just need at least
            # one populated key on file.
            if not ref_id:
                has_any_byo = (
                    UserProviderAPIKey.active_objects.filter(user=request.user)
                    .exclude(api_key__isnull=True)
                    .exclude(api_key="")
                    .exists()
                )
                if not has_any_byo:
                    return Response(
                        {
                            "code": "BYOK_NO_KEYS",
                            "message": _(
                                "Add at least one BYO provider key before setting BYO active."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                pref.active_wallet_type = UserWalletPreferenceTypeChoice.BYO
                pref.active_wallet_ref_id = None
            else:
                if (
                    not ref_id.isdigit()
                    or not UserProviderAPIKey.active_objects.filter(
                        pk=ref_id, user=request.user
                    ).exists()
                ):
                    return Response(
                        {
                            "code": "WALLET_NOT_FOUND",
                            "message": _("BYO key not found."),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                pref.active_wallet_type = UserWalletPreferenceTypeChoice.BYO
                pref.active_wallet_ref_id = ref_id
        elif wallet_type == UserWalletPreferenceTypeChoice.LITELLM:
            if not is_flag_enabled_for_user(request.user, "enable_litellm_wallet"):
                return Response(
                    {
                        "code": "LITELLM_DISABLED",
                        "message": _("LiteLLM wallet type is currently disabled."),
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            visible_keys = LiteLLMKey.visible_for_user(request.user)
            if not ref_id:
                if not visible_keys.exists():
                    return Response(
                        {
                            "code": "LITELLM_NO_KEYS",
                            "message": _(
                                "Set up a LiteLLM key before setting LITELLM active."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                return Response(
                    {
                        "code": "WALLET_NEEDS_REF",
                        "message": _("Choose which LiteLLM key to activate."),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not _is_uuid(ref_id) or not visible_keys.filter(pk=ref_id).exists():
                return Response(
                    {
                        "code": "WALLET_NOT_FOUND",
                        "message": _("LiteLLM key not found or no longer accessible."),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            pref.active_wallet_type = UserWalletPreferenceTypeChoice.LITELLM
            pref.active_wallet_ref_id = ref_id

        try:
            pref.save()
        except ValidationError as exc:
            return _validation_response(exc)

        return Response(
            {
                "active_wallet": ActiveWalletRefSerializer(
                    {
                        "type": pref.active_wallet_type,
                        "ref_id": pref.active_wallet_ref_id,
                    }
                ).data,
            }
        )


def _socratic_unavailable_response() -> Response:
    return Response(
        {
            "detail": _(
                "Couldn't reach Socratic Bots to check the bots using this key. "
                "Nothing was changed; try again shortly."
            )
        },
        status=status.HTTP_502_BAD_GATEWAY,
    )


class LiteLLMKeyViewSet(
    viewsets.GenericViewSet,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
):
    """
    User-scoped CRUD on the caller's *self-served* LiteLLM keys.

    Admin-issued individual (`ADMIN_USER`) and cohort (`ADMIN_GROUP`) keys are
    visible to the user via GET /wallets/ but are not mutable here — those are
    managed by superadmins via Django admin per spec §5.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = LiteLLMKeyReadSerializer

    def get_queryset(self):
        # Only the caller's USER-source keys are mutable here.
        return LiteLLMKey.objects.filter(
            source=LiteLLMKeySourceChoice.USER,
            owner_user=self.request.user,
        )

    def create(self, request, *args, **kwargs):
        write = LiteLLMKeyCreateSerializer(data=request.data)
        write.is_valid(raise_exception=True)
        key = LiteLLMKey.objects.create(
            label=write.validated_data["label"],
            base_url=write.validated_data["base_url"],
            api_key=write.validated_data[
                "api_key"
            ],  # EncryptedCharField encrypts on save
            background_model=write.validated_data["background_model"],
            source=LiteLLMKeySourceChoice.USER,
            owner_user=request.user,
            created_by=request.user,
        )
        return Response(
            LiteLLMKeyReadSerializer(key).data, status=status.HTTP_201_CREATED
        )

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        write = LiteLLMKeyUpdateSerializer(data=request.data, partial=True)
        write.is_valid(raise_exception=True)

        changed = []
        for field in ("label", "background_model"):
            if field in write.validated_data:
                setattr(instance, field, write.validated_data[field])
                changed.append(field)
        if changed:
            instance.save(update_fields=changed + ["updated_at"])
        return Response(LiteLLMKeyReadSerializer(instance).data)

    def destroy(self, request, *args, **kwargs):
        # `reset_pref_on_litellm_delete` (billing/signals.py) handles the
        # cascade-reset of UserWalletPreference for any user whose active
        # wallet pointed at this key.
        try:
            litellm_key_service.delete_key(self.get_object())
        except LiteLLMKeyDependencyError:
            return _socratic_unavailable_response()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], url_path="dependents")
    def dependents(self, request, pk=None):
        """Socratic bots that stop answering if this key is deleted."""
        try:
            bots = litellm_key_service.bot_dependents(self.get_object())
        except LiteLLMKeyDependencyError:
            return _socratic_unavailable_response()
        return Response(
            LiteLLMKeyDependentsSerializer({"bot_count": len(bots), "bots": bots}).data
        )

    @action(detail=False, methods=["post"], url_path="test")
    def test_unsaved(self, request):
        """Probe an unsaved {base_url, api_key} pair so the modal can verify
        the LiteLLM proxy is reachable before persisting the row. Always 200;
        a failed probe is communicated via the `ok` field in the body."""
        s = LiteLLMTestRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = probe_litellm_connection(
            s.validated_data["base_url"],
            s.validated_data["api_key"],
        )
        return Response(self._test_response(result))

    @action(detail=True, methods=["post"], url_path="test")
    def test_saved(self, request, pk=None):
        """Probe a stored key. Restricted to keys the user owns (USER source)
        per the viewset's queryset filter."""
        key = self.get_object()
        result = probe_litellm_connection(key.base_url, key.api_key)
        return Response(self._test_response(result))

    @staticmethod
    def _test_response(result):
        return LiteLLMTestResponseSerializer(
            {
                "ok": result.ok,
                "models": result.model_names,
                "recommended_models": recommend_background_models(result.model_names),
                "error": result.error,
            }
        ).data


class SystemRefillPolicyViewSet(viewsets.ViewSet):
    """Singleton endpoints for reading/updating the platform refill default. Admin-only."""

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def list(self, request):
        policy = SystemRefillPolicy.load()
        return Response(SystemRefillPolicySerializer(policy).data)

    def partial_update(self, request, pk=None):
        policy = SystemRefillPolicy.load()
        serializer = SystemRefillPolicySerializer(
            policy, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class GroupWalletViewSet(viewsets.GenericViewSet, mixins.UpdateModelMixin):
    """
    Owner-scoped endpoints for managing a group's wallet policy and allocations.
    Admins can also operate on any group via the admin-only actions (fund).
    """

    permission_classes = [IsAuthenticated]
    serializer_class = GroupWalletReadSerializer

    def get_queryset(self):
        user = self.request.user
        qs = GroupWallet.objects.select_related("group", "group__group_owner")
        if GroupWalletService.is_admin(user):
            return qs
        return qs.filter(group__group_owner=user, group__is_active=True)

    # --- Owner-facing reads ------------------------------------------------

    @action(detail=False, methods=["get"], url_path="owned")
    def owned(self, request):
        groups = GroupWalletService.list_owned_groups(request.user)
        serializer = OwnedGroupSerializer(groups, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="members")
    def members(self, request, pk=None):
        group_wallet = self.get_object()
        users = (
            group_wallet.group.users.all()
            .select_related("wallet", "refill_override")
            .prefetch_related(MEMBER_SPEND_PREFETCH)
        )
        serializer = MemberRowSerializer(users, many=True)
        return Response(serializer.data)

    # --- Owner-facing writes ----------------------------------------------

    def partial_update(self, request, pk=None):
        group_wallet = self.get_object()
        serializer = GroupWalletWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = GroupWalletService.update_group_policy(
                UpdateGroupPolicyRequest(
                    group_wallet_id=group_wallet.id,
                    owner=request.user,
                    refill_amount=data.get("refill_amount"),
                    refill_period_days=data.get("refill_period_days"),
                    refill_cap=data.get("refill_cap"),
                    litellm_member_cap=data.get("litellm_member_cap"),
                    is_active=data.get("is_active"),
                    clear_amount=data["clear_amount"],
                    clear_period=data["clear_period"],
                    clear_refill_cap=data["clear_refill_cap"],
                    clear_litellm_member_cap=data["clear_litellm_member_cap"],
                )
            )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return _validation_response(exc)

        return Response(GroupWalletReadSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="allocate")
    def allocate(self, request, pk=None):
        group_wallet = self.get_object()
        serializer = AllocateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            _owner_row, member_row = GroupWalletService.allocate_to_member(
                AllocateToMemberRequest(
                    group_wallet_id=group_wallet.id,
                    owner=request.user,
                    recipient_user_id=data["recipient_user_id"],
                    amount=data["amount"],
                    note=data.get("note", ""),
                )
            )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return _validation_response(exc)
        except User.DoesNotExist:
            return Response(
                {"detail": "Recipient not found."}, status=status.HTTP_404_NOT_FOUND
            )

        group_wallet.refresh_from_db()
        recipient = (
            User.objects.select_related("wallet", "refill_override")
            .prefetch_related(MEMBER_SPEND_PREFETCH)
            .get(pk=data["recipient_user_id"])
        )
        return Response(
            {
                "groupWallet": GroupWalletReadSerializer(group_wallet).data,
                "transaction": TransactionSerializer(member_row).data,
                "recipient": MemberRowSerializer(recipient).data,
            }
        )

    @action(
        detail=True,
        methods=["post"],
        url_path="fund",
        permission_classes=[IsAuthenticated, IsSuperAdmin],
    )
    def fund(self, request, pk=None):
        group_wallet = self.get_object()
        serializer = FundBudgetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = GroupWalletService.fund_group_budget(
                FundGroupBudgetRequest(
                    group_wallet_id=group_wallet.id,
                    actor=request.user,
                    amount=data["amount"],
                    note=data.get("note", ""),
                )
            )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return _validation_response(exc)
        return Response(GroupWalletReadSerializer(updated).data)

    # --- Gateway keys issued to the group (owner or admin) ---------------

    @action(
        detail=True,
        methods=["get"],
        url_path=r"gateway-keys/(?P<key_id>[^/.]+)/models",
    )
    def gateway_key_models(self, request, pk=None, key_id=None):
        """The models this key's gateway serves, for the background-model picker."""
        options = litellm_key_service.background_model_options(
            self._gateway_key(key_id)
        )
        return Response(
            LiteLLMTestResponseSerializer(
                {
                    "ok": bool(options.models),
                    "models": options.models,
                    "recommended_models": options.recommended,
                    "error": options.error,
                }
            ).data
        )

    @action(
        detail=True,
        methods=["patch"],
        url_path=r"gateway-keys/(?P<key_id>[^/.]+)",
    )
    def gateway_key(self, request, pk=None, key_id=None):
        key = self._gateway_key(key_id)
        serializer = GatewayKeyUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            litellm_key_service.set_background_model(
                key, serializer.validated_data["background_model"]
            )
        except BackgroundModelNotServed:
            return Response(
                {"background_model": [_("This gateway does not serve that model.")]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(GroupWalletReadSerializer(self.get_object()).data)

    def _gateway_key(self, key_id):
        group_wallet = self.get_object()
        try:
            return litellm_key_service.group_key(group_wallet.group, key_id)
        except LiteLLMKey.DoesNotExist as error:
            raise Http404 from error

    # --- Per-member override (owner or admin) ------------------------------

    @action(
        detail=True,
        methods=["put", "delete"],
        url_path=r"members/(?P<user_id>[^/.]+)/override",
    )
    def member_override(self, request, pk=None, user_id=None):
        group_wallet = self.get_object()
        try:
            target = User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return Response(
                {"detail": "Member not found."}, status=status.HTTP_404_NOT_FOUND
            )

        if target.access_code_group_id != group_wallet.group_id:
            return Response(
                {"detail": "User is not a member of this group."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if request.method.lower() == "delete":
            try:
                GroupWalletService.remove_user_override(request.user, target.id)
            except PermissionDenied as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
            return Response(status=status.HTTP_204_NO_CONTENT)

        serializer = UpsertUserOverrideSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            override = GroupWalletService.upsert_user_override(
                UpsertUserOverrideRequest(
                    owner_or_admin=request.user,
                    target_user_id=target.id,
                    refill_amount=data.get("refill_amount"),
                    refill_period_days=data.get("refill_period_days"),
                    refill_cap=data.get("refill_cap"),
                    litellm_cap=data.get("litellm_cap"),
                    reason=data.get("reason", ""),
                    clear_amount=data["clear_amount"],
                    clear_period=data["clear_period"],
                    clear_refill_cap=data["clear_refill_cap"],
                    clear_litellm_cap=data["clear_litellm_cap"],
                )
            )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except ValidationError as exc:
            return _validation_response(exc)

        target.refresh_from_db()
        return Response(
            {
                "override": (
                    UserRefillOverrideSerializer(override).data if override else None
                ),
                "member": MemberRowSerializer(target).data,
            }
        )
