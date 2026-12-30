"""What a user's model calls cost: tokens, money and energy, per model."""

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from django.db.models import Count, Sum
from django.utils import timezone

from api_keys.constants import BillingModeChoice
from billing.constants import USAGE_PERIOD_DAYS, TransactionTypeChoice
from billing.models import Transaction
from conversations.constants import Provider
from conversations.models import Message
from core.services.energy_service import compute_relatable_stats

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
    cached_input_tokens,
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
        "cached_input_tokens": cached_input_tokens or 0,
        "total_tokens": input_tokens + output_tokens,
        "total_cost": "—" if unpriced else (f"${cost:.6f}" if cost else "$0.00"),
        "total_cost_decimal": cost,
        "is_estimated": is_estimated,
        "transaction_count": transaction_count,
    }


def period_start(period: str) -> Optional[datetime]:
    """When a named period began; None covers all time."""
    days = USAGE_PERIOD_DAYS.get(period)
    return timezone.now() - timedelta(days=days) if days else None


def model_usage(
    user, platform: str, since: Optional[datetime] = None
) -> Dict[str, Any]:
    """Per-model token and cost totals behind the dashboard's token cards.

    Two groupings, deliberately kept apart. DARE-billed rows group by the
    ``llm`` foreign key, so a model renamed after the fact still reports as
    a single row; once a model is deleted they fall back to the name the
    transaction kept. Proxy-routed rows have no such row to point at, so they
    group by the identifier the gateway served; their cost comes from the
    reference registry and was never charged, which ``is_estimated`` says
    out loud rather than letting it read as spend.
    """
    base_qs = Transaction.objects.filter(
        user=user,
        type=TransactionTypeChoice.DEBIT,
        platform=platform,
    )
    if since:
        base_qs = base_qs.filter(created_at__gte=since)

    token_sums = {
        "input_tokens": Sum("input_tokens"),
        "output_tokens": Sum("output_tokens"),
        "cached_input_tokens": Sum("cached_input_tokens"),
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
            cached_input_tokens=stat["cached_input_tokens"],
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
            cached_input_tokens=stat["cached_input_tokens"],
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
            cached_input_tokens=stat["cached_input_tokens"],
            transaction_count=stat["transaction_count"],
        )
        for stat in base_qs.filter(llm__isnull=True)
        .exclude(billing_mode=BillingModeChoice.LITELLM)
        .values("llm_name")
        .annotate(total_cost=Sum("amount"), **token_sums)
    ]

    models_billing_stats.sort(key=lambda row: row["total_cost_decimal"], reverse=True)

    # Summed from the rows above rather than re-queried, so the totals can
    # never disagree with the breakdown the user is looking at.
    charged = sum(
        row["total_cost_decimal"]
        for row in models_billing_stats
        if not row["is_estimated"]
    )
    estimated = sum(
        row["total_cost_decimal"] for row in models_billing_stats if row["is_estimated"]
    )
    total_input_tokens = sum(row["input_tokens"] for row in models_billing_stats)
    total_output_tokens = sum(row["output_tokens"] for row in models_billing_stats)

    return {
        "models_billing_stats": models_billing_stats,
        "overall_stats": {
            "total_cost": f"${charged:.6f}" if charged else "$0.00",
            "total_cost_decimal": charged,
            "estimated_cost": f"${estimated:.6f}" if estimated else "$0.00",
            "estimated_cost_decimal": estimated,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_cached_input_tokens": sum(
                row["cached_input_tokens"] for row in models_billing_stats
            ),
            "total_tokens": total_input_tokens + total_output_tokens,
            "total_transactions": sum(
                row["transaction_count"] for row in models_billing_stats
            ),
        },
    }


def energy_usage(
    user, platform: str, since: Optional[datetime] = None
) -> Dict[str, Any]:
    """Estimated energy, carbon and water behind the user's AI replies."""
    base_qs = Message.active_objects.filter(
        conversation__user=user,
        conversation__source=platform,
        energy_wh__isnull=False,
        energy_wh__gt=0,
    )
    if since:
        base_qs = base_qs.filter(created_at__gte=since)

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
                "llm_id": row["llm__id"],
                "llm_name": name,
                "llm_identifier": identifier,
                "llm_provider": provider,
                "energy_wh": float(row["energy_wh_sum"] or 0),
                "carbon_g": float(row["carbon_g_sum"] or 0),
                "water_ml": float(row["water_ml_sum"] or 0),
                "message_count": row["message_count"],
            }
        )

    return {
        "overall_stats": {
            "total_energy_wh": round(total_energy, 4),
            "total_carbon_g": round(total_carbon, 4),
            "total_water_ml": round(total_water, 4),
            "message_count": message_count,
        },
        "relatable_stats": {
            "phone_battery_pct": round(relatable.phone_battery_pct, 4),
            "google_searches_equiv": round(relatable.google_searches_equiv, 2),
            "led_bulb_seconds": round(relatable.led_bulb_seconds, 2),
            "netflix_seconds": round(relatable.netflix_seconds, 2),
            "ev_meters": round(relatable.ev_meters, 2),
            "fridge_seconds": round(relatable.fridge_seconds, 2),
            "human_thinking_seconds": round(relatable.human_thinking_seconds, 2),
        },
        "models_breakdown": models_breakdown,
    }
