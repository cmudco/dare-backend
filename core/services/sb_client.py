"""
Typed client for the Socratic Bots internal endpoints that DARE calls.

Caching: ``get_bot_billing_config`` is hot — every LLM call into a bot
conversation runs through the wallet router. We cache for 60s using Django's
default cache. Invalidate via ``invalidate_bot_billing_config`` when the SB
side mutates a bot's owner / publish state or public deployment budget.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, Optional

import requests
from django.conf import settings
from django.core.cache import cache
from djangorestframework_camel_case.util import underscoreize

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BotBillingConfig:
    """Snapshot of a Socratic bot's billing config as DARE sees it.

    Per the new SB rule, billing always follows: chatter pays if
    authenticated; otherwise (anonymous public-bot traffic) the bot owner
    pays. Public deployment caps remain as a separate safety guard.
    """

    bot_id: int
    owner_dare_user_id: Optional[int]
    budget: Optional[Decimal]
    budget_used: Decimal
    is_publicly_deployed: bool
    is_active: bool
    # Picker id of the chat model the owner saved on the bot: the only model
    # the owner's LiteLLM key may be spent on inside its conversations.
    chat_model_ref: Optional[str] = None
    tracking_model_ref: Optional[str] = None
    # DARE files the bot answers from.
    file_ids: tuple[int, ...] = ()
    # The bot's saved model, prompts and limits, in the chat socket's own keys.
    chat_settings: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class SocraticBotDependency:
    bot_id: int
    bot_title: str
    bot_group_id: int
    bot_group_title: str
    usage_type: str
    owner_email: str
    owner_dare_id: Optional[int]


@dataclass(frozen=True)
class SocraticModelDependencies:
    model_id: int
    bots: tuple[SocraticBotDependency, ...]


@dataclass(frozen=True)
class SocraticNullificationResult:
    affected_bot_count: int
    affected_owner_dare_ids: tuple[int, ...]


class SocraticBooksRequestError(RuntimeError):
    """Raised when a configured Socratic Bots integration cannot complete a call."""


class SocraticBooksClient:
    """Authenticated internal Socratic Bots calls invoked from DARE."""

    REQUEST_TIMEOUT = 5  # seconds
    BILLING_CONFIG_TTL = 60  # seconds

    @classmethod
    def _base_url(cls) -> str:
        return os.getenv("SOCRATIC_BOTS_BACKEND_URL", "").rstrip("/")

    @classmethod
    def _headers(cls) -> Optional[dict]:
        key = getattr(settings, "DARE_INTERNAL_KEY", "")
        if not key:
            return None
        return {"X-Internal-Key": key}

    @classmethod
    def is_configured(cls) -> bool:
        """Return whether this DARE deployment is connected to Socratic Bots."""
        return bool(cls._base_url())

    @classmethod
    def _required_connection(cls) -> tuple[str, dict[str, str]]:
        base_url = cls._base_url()
        headers = cls._headers()
        if not base_url:
            raise SocraticBooksRequestError(
                "Socratic Bots backend URL is not configured."
            )
        if not headers:
            raise SocraticBooksRequestError(
                "DARE_INTERNAL_KEY is not configured for Socratic Bots requests."
            )
        return base_url, headers

    @staticmethod
    def _response_value(data: dict[str, Any], snake: str, camel: str, default=None):
        if snake in data:
            return data[snake]
        return data.get(camel, default)

    @classmethod
    def get_model_dependencies(cls, model_id: int) -> SocraticModelDependencies:
        """Return Socratic bots that currently store the DARE model ID."""
        bots = cls._get_dependencies(
            f"/api/bots/internal/model-dependents/{model_id}/",
            subject=f"model {model_id}",
        )
        return SocraticModelDependencies(model_id=model_id, bots=bots)

    @classmethod
    def get_litellm_key_dependencies(
        cls, key_id: str
    ) -> tuple[SocraticBotDependency, ...]:
        """Return Socratic bots whose model routes through the LiteLLM key."""
        return cls._get_dependencies(
            f"/api/bots/internal/litellm-key-dependents/{key_id}/",
            subject=f"LiteLLM key {key_id}",
        )

    @classmethod
    def nullify_model_references(
        cls,
        model_id: int,
    ) -> SocraticNullificationResult:
        """Clear a deleted DARE model from Socratic bots and deactivate them."""
        return cls._nullify(
            f"/api/bots/internal/nullify-model/{model_id}/",
            subject=f"model {model_id}",
        )

    @classmethod
    def nullify_litellm_key_references(cls, key_id: str) -> SocraticNullificationResult:
        """Clear a deleted LiteLLM key's models from bots and deactivate them."""
        return cls._nullify(
            f"/api/bots/internal/nullify-litellm-key/{key_id}/",
            subject=f"LiteLLM key {key_id}",
        )

    @classmethod
    def _get_dependencies(
        cls, path: str, *, subject: str
    ) -> tuple[SocraticBotDependency, ...]:
        base_url, headers = cls._required_connection()
        try:
            response = requests.get(
                f"{base_url}{path}",
                headers=headers,
                timeout=cls.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise SocraticBooksRequestError(
                f"Could not check Socratic Bots dependencies: {exc}"
            ) from exc

        if response.status_code != 200:
            logger.error(
                "dependency check returned %s for %s: %s",
                response.status_code,
                subject,
                response.text[:200],
            )
            raise SocraticBooksRequestError(
                "Socratic Bots rejected the model dependency check."
            )

        try:
            body = response.json()
            raw_bots = cls._response_value(body, "dependent_bots", "dependentBots", [])
            bots = []
            for bot in raw_bots:
                owner_dare_id = cls._response_value(bot, "owner_dare_id", "ownerDareId")
                bots.append(
                    SocraticBotDependency(
                        bot_id=int(cls._response_value(bot, "bot_id", "botId")),
                        bot_title=str(
                            cls._response_value(bot, "bot_title", "botTitle", "")
                        ),
                        bot_group_id=int(
                            cls._response_value(bot, "bot_group_id", "botGroupId")
                        ),
                        bot_group_title=str(
                            cls._response_value(
                                bot, "bot_group_title", "botGroupTitle", ""
                            )
                        ),
                        usage_type=str(
                            cls._response_value(bot, "usage_type", "usageType", "")
                        ),
                        owner_email=str(
                            cls._response_value(bot, "owner_email", "ownerEmail", "")
                        ),
                        owner_dare_id=(
                            int(owner_dare_id) if owner_dare_id is not None else None
                        ),
                    )
                )
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise SocraticBooksRequestError(
                "Socratic Bots returned an invalid dependency response."
            ) from exc
        return tuple(bots)

    @classmethod
    def _nullify(cls, path: str, *, subject: str) -> SocraticNullificationResult:
        base_url, headers = cls._required_connection()
        try:
            response = requests.post(
                f"{base_url}{path}",
                headers=headers,
                timeout=cls.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise SocraticBooksRequestError(
                f"Could not update Socratic Bots model references: {exc}"
            ) from exc

        if response.status_code != 200:
            logger.error(
                "reference cleanup returned %s for %s: %s",
                response.status_code,
                subject,
                response.text[:200],
            )
            raise SocraticBooksRequestError(
                "Socratic Bots rejected the model reference cleanup."
            )

        try:
            body = response.json()
            owner_ids = cls._response_value(
                body,
                "affected_owner_dare_ids",
                "affectedOwnerDareIds",
                [],
            )
            affected_count = cls._response_value(
                body,
                "affected_bots_count",
                "affectedBotsCount",
                0,
            )
            return SocraticNullificationResult(
                affected_bot_count=int(affected_count),
                affected_owner_dare_ids=tuple(int(owner_id) for owner_id in owner_ids),
            )
        except (AttributeError, TypeError, ValueError) as exc:
            raise SocraticBooksRequestError(
                "Socratic Bots returned an invalid cleanup response."
            ) from exc

    @classmethod
    def _billing_config_cache_key(cls, bot_id: int) -> str:
        return f"sb:bot:billing-config:{bot_id}"

    @classmethod
    def get_bot_billing_config(cls, bot_id: int) -> Optional[BotBillingConfig]:
        """Fetch and cache the bot's billing config.

        Returns ``None`` when the bot does not exist or the call fails — the
        wallet router treats absence as "fall back to legacy behavior" so a
        transient SB outage cannot block billing entirely.
        """
        cache_key = cls._billing_config_cache_key(bot_id)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        base = cls._base_url()
        headers = cls._headers()
        if not base or not headers:
            logger.error(
                "SocraticBooksClient unconfigured: base=%r headers_present=%s",
                base,
                headers is not None,
            )
            return None

        url = f"{base}/api/bots/internal/{bot_id}/billing-config/"
        try:
            response = requests.get(url, headers=headers, timeout=cls.REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            logger.error("billing-config request failed for bot %s: %s", bot_id, exc)
            return None

        if response.status_code == 404:
            return None
        if response.status_code != 200:
            logger.error(
                "billing-config returned %s for bot %s: %s",
                response.status_code,
                bot_id,
                response.text[:200],
            )
            return None

        body = response.json()
        try:
            config = BotBillingConfig(
                bot_id=int(body["botId"]),
                owner_dare_user_id=body.get("ownerDareUserId"),
                budget=(
                    Decimal(body["budget"]) if body.get("budget") is not None else None
                ),
                budget_used=Decimal(body.get("budgetUsed") or "0"),
                is_publicly_deployed=bool(body.get("isPubliclyDeployed", False)),
                is_active=bool(body.get("isActive", True)),
                chat_model_ref=body.get("chatModelDareId"),
                tracking_model_ref=body.get("trackingModelDareId"),
                file_ids=tuple(int(pk) for pk in body.get("dareFileIds") or ()),
                chat_settings=underscoreize(body.get("chatSettings") or {}),
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.error("billing-config payload malformed for bot %s: %s", bot_id, exc)
            return None

        cache.set(cache_key, config, cls.BILLING_CONFIG_TTL)
        return config

    @classmethod
    def reread_bot_billing_config(cls, bot_id: int) -> Optional[BotBillingConfig]:
        """Fetch the config again when the cached one may be out of date.

        At most once per bot per window, so requests naming something the bot
        does not have can't turn every turn into a call to SB.
        """
        if cache.add(f"sb:bot:billing-config-reread:{bot_id}", True, 10):
            cls.invalidate_bot_billing_config(bot_id)
        return cls.get_bot_billing_config(bot_id)

    @classmethod
    def invalidate_bot_billing_config(cls, bot_id: int) -> None:
        """Drop the cached config so the next call sees fresh data."""
        cache.delete(cls._billing_config_cache_key(bot_id))

    @classmethod
    def update_bot_budget(cls, bot_id: int, cost: Decimal) -> bool:
        """Increment Socratic Bots public deployment budget usage."""
        if cost is None or cost <= 0:
            return True

        base = cls._base_url()
        headers = cls._headers()
        if not base or not headers:
            logger.error(
                "SocraticBooksClient unconfigured for budget update: base=%r headers_present=%s",
                base,
                headers is not None,
            )
            return False

        url = f"{base}/api/bots/internal/update-budget/"
        try:
            response = requests.post(
                url,
                headers=headers,
                json={"bot_id": bot_id, "cost": str(cost)},
                timeout=cls.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            logger.error("update-budget request failed for bot %s: %s", bot_id, exc)
            return False

        if response.status_code != 200:
            logger.error(
                "update-budget returned %s for bot %s: %s",
                response.status_code,
                bot_id,
                response.text[:200],
            )
            return False

        cls.invalidate_bot_billing_config(bot_id)
        try:
            body = response.json()
            cap_status = body.get("cap_status") or body.get("capStatus")
            if cap_status in ("APPROACHING_CAP", "CAP_REACHED"):
                logger.warning(
                    "bot %s cap_status=%s after debit (used=%s of %s)",
                    bot_id,
                    cap_status,
                    body.get("budget_used") or body.get("budgetUsed"),
                    body.get("budget"),
                )
        except (ValueError, AttributeError):
            pass
        return True

    @classmethod
    def delete_user(cls, dare_user_id: int) -> bool:
        """Delete the Socratic Bots account linked to a DARE user.

        Called during account expunge. Returns ``True`` when the SB account
        was deleted or none exists (404); ``False`` when SB is unreachable or
        unconfigured, so the caller can surface a warning.
        """
        base = cls._base_url()
        headers = cls._headers()
        if not base or not headers:
            logger.error(
                "SocraticBooksClient unconfigured for user delete: base=%r headers_present=%s",
                base,
                headers is not None,
            )
            return False

        url = f"{base}/api/users/internal/delete-user/"
        try:
            response = requests.post(
                url,
                headers=headers,
                json={"dare_user_id": dare_user_id},
                timeout=cls.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            logger.error(
                "delete-user request failed for DARE user %s: %s", dare_user_id, exc
            )
            return False

        if response.status_code in (200, 404):
            return True

        logger.error(
            "delete-user returned %s for DARE user %s: %s",
            response.status_code,
            dare_user_id,
            response.text[:200],
        )
        return False
