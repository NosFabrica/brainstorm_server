"""LOCAL-only billing test surface: seeding the fake Flash, and a webhook emitter
that signs a synthetic payload with the real secret and POSTs it at our own
receiver — exercising the genuine verify → dedupe → entitlement path.

Mounted only when `deploy_environment == LOCAL` (see `include_billing_routers`).
"""

import json
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core import flash_fake
from app.core.config import settings
from app.core.flash_plan_cache import fresh_key, last_good_key
from app.core.redis_db import redis_client
from app.services.flash_webhook_service import compute_signature

router = APIRouter()


class FakeSubscriptionBody(BaseModel):
    """One subscription as Flash sends it: its field names, dates as strings."""

    model_config = ConfigDict(extra="allow")

    id: str
    status: str
    service_id: str = Field(alias="serviceId")
    plan_id: str = Field(alias="planId")

    @model_validator(mode="after")
    def _only_flash_fields(self) -> "FakeSubscriptionBody":
        unknown = sorted(set(self.model_extra or {}) - flash_fake.SUBSCRIPTION_FIELDS)
        if unknown:
            raise ValueError(f"Not Flash subscription fields: {unknown}")
        return self


@router.put(path="/subscription", summary="Dev: set one fake Flash subscription")
async def set_fake_subscription_endpoint(body: FakeSubscriptionBody):
    flash_fake.set_subscription(body.model_dump(by_alias=True))
    return {"ok": True, "mock_enabled": settings.flash_mock_enabled}


@router.delete(
    path="/subscription/{subscription_id}",
    summary="Dev: remove one fake Flash subscription",
)
async def remove_fake_subscription_endpoint(subscription_id: str):
    return {"removed": flash_fake.remove_subscription(subscription_id)}


class FakePlanBody(BaseModel):
    """One plan, taken and stored in Flash's own field names so the fake and the
    real read parse identically. Only what the pricing page uses."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    service_id: str = Field(alias="serviceId")
    name: str
    amount: str
    currency: str = "USD"
    billing_interval: str | None = Field(default=None, alias="billingInterval")
    description: str | None = None
    features: list[str] | None = None
    not_included: list[str] | None = Field(default=None, alias="notIncluded")
    sort_order: int = Field(default=0, alias="sortOrder")
    status: str = "active"
    # Nothing synthesizes a checkout URL any more, so a fake plan without one
    # rehearses a plan we cannot sell — and drops off the local pricing page.
    signup_url: str | None = Field(default=None, alias="signupUrl")


async def _forget_cached_plans(service_id: str) -> None:
    await redis_client.delete(fresh_key(service_id), last_good_key(service_id))


@router.put(path="/plan", summary="Dev: set one fake Flash plan")
async def set_fake_plan_endpoint(body: FakePlanBody):
    flash_fake.set_plan(body.model_dump(by_alias=True))
    await _forget_cached_plans(body.service_id)
    return {"ok": True, "mock_enabled": settings.flash_mock_enabled}


@router.delete(
    path="/plan/{service_id}/{plan_id}", summary="Dev: remove one fake Flash plan"
)
async def remove_fake_plan_endpoint(service_id: str, plan_id: str):
    removed = flash_fake.remove_plan(service_id, plan_id)
    await _forget_cached_plans(service_id)
    return {"removed": removed}


class EmitWebhookBody(BaseModel):
    event: str
    data: dict


@router.post(
    path="/emit-webhook",
    summary="Dev: sign a synthetic Flash webhook and deliver it to ourselves",
)
async def emit_webhook_endpoint(body: EmitWebhookBody):
    if not settings.flash_webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="flash_webhook_secret is empty; nothing to sign with",
        )

    payload = {
        "event": body.event,
        "timestamp": datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "data": body.data,
    }
    raw = json.dumps(payload).encode()
    now = int(time.time())
    signature = compute_signature(settings.flash_webhook_secret, now, raw)

    # Delivered through the real route, in-process: the ASGI transport walks the
    # same verify → record → ack path a genuine delivery does.
    from app.api import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://flash-dev-emitter"
    ) as client:
        response = await client.post(
            "/webhooks/flash",
            content=raw,
            headers={
                "Flash-Signature": f"t={now},v1={signature}",
                "Content-Type": "application/json",
            },
        )

    return {
        "delivered_status": response.status_code,
        "delivered_body": response.json(),
    }
