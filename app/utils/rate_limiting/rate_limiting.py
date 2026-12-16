import hashlib
import ipaddress
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.core.config import settings
from app.core.loggr import loggr
from app.core.redis_db import get_redis_client

logger = loggr.get_logger(__name__)


@dataclass(frozen=True)
class RateLimitPolicy:
    """A named throttle: which bucket, how many requests, over what window."""

    key_prefix: str
    limit: int
    window_seconds: int


GRAPERANK_POLICY = RateLimitPolicy(key_prefix="graperank", limit=3, window_seconds=1800)
AI_READER_WINDOW_SECONDS = 60


async def _enforce_window(key: str, limit: int, window_seconds: int) -> None:
    redis_client = get_redis_client()
    current = await redis_client.incr(key)
    if current == 1:
        await redis_client.expire(key, window_seconds)
    if current > limit:
        retry_after = await redis_client.ttl(key)
        if retry_after == -1:
            # A counter with no expiry: the EXPIRE after its first INCR never
            # landed (a timeout, a cancelled request). Without one it would
            # refuse its caller for good, so it gets one now and this window
            # is the last it refuses for.
            await redis_client.expire(key, window_seconds)
        if retry_after < 1:
            retry_after = window_seconds
        logger.warning(
            "rate limit hit: bucket=%s limit=%d/%ds", key, limit, window_seconds
        )
        raise HTTPException(
            status_code=429,
            detail="Too many requests",
            headers={"Retry-After": str(retry_after)},
        )


def resolve_client_ip(request: Request) -> str:
    """The X-Forwarded-For hop our own proxy wrote; the leading entries are client-controlled."""
    hops_back = settings.trusted_proxy_hops
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]

    if 1 <= hops_back <= len(hops):
        return hops[-hops_back]

    if hops:
        logger.warning(
            "X-Forwarded-For carried %d hop(s) but trusted_proxy_hops=%d; "
            "falling back to the direct peer, which is shared behind a proxy "
            "and will throttle unrelated callers together",
            len(hops),
            hops_back,
        )

    return request.client.host if request.client else "unknown"


def client_bucket(ip_address: str) -> str:
    """IPv6 callers are bucketed by /64: one host normally holds the whole prefix."""
    try:
        address = ipaddress.ip_address(ip_address)
    except ValueError:
        return ip_address
    if address.version == 4:
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network(f"{address}/64", strict=False))


async def validate_rate_limit(ip_address: str, policy: RateLimitPolicy) -> None:
    """Fixed-window rate limit per IP; 429 once the window's count exceeds the limit."""
    await _enforce_window(
        f"rate_limit:{policy.key_prefix}:{client_bucket(ip_address)}",
        policy.limit,
        policy.window_seconds,
    )


def rate_limit(policy: RateLimitPolicy):
    """A FastAPI dependency enforcing ``policy`` per client IP."""

    async def dependency(request: Request) -> None:
        await validate_rate_limit(resolve_client_ip(request), policy)

    return dependency


def rate_limit_per_ip(
    key_prefix: str, limit: Callable[[], int], window_seconds: int
) -> Callable[[Request], Awaitable[None]]:
    """Like ``rate_limit``, but ``limit`` is read on every request (a setting)."""

    async def dependency(request: Request) -> None:
        await validate_rate_limit(
            resolve_client_ip(request),
            RateLimitPolicy(key_prefix, limit(), window_seconds),
        )

    return dependency


rate_limit_login_challenge = rate_limit_per_ip(
    "login_challenge", lambda: settings.login_challenge_rate_limit_per_minute, 60
)
rate_limit_login_verify = rate_limit_per_ip(
    "login_verify", lambda: settings.login_verify_rate_limit_per_minute, 60
)
# Bounds Observer rows minted from throwaway keypairs.
rate_limit_login_new_observer = rate_limit_per_ip(
    "login_new_observer", lambda: settings.login_new_observer_rate_limit_per_hour, 3600
)
# The passkey vault's unauthenticated half: issuing challenges, and opening a vault.
rate_limit_passkey_challenge = rate_limit_per_ip(
    "passkey_challenge", lambda: settings.passkey_challenge_rate_limit_per_minute, 60
)
rate_limit_passkey_open = rate_limit_per_ip(
    "passkey_open", lambda: settings.passkey_open_rate_limit_per_minute, 60
)
rate_limit_nip05 = rate_limit_per_ip(
    "nip05", lambda: settings.nip05_rate_limit_per_minute, 60
)

# Every POST /user/graperank call; GRAPERANK_POLICY counts only queued runs.
GRAPERANK_CALLS_WINDOW_SECONDS = 600
rate_limit_graperank_calls_per_ip = rate_limit_per_ip(
    "graperank_calls",
    lambda: settings.graperank_ip_rate_limit_per_10_minutes,
    GRAPERANK_CALLS_WINDOW_SECONDS,
)

FOLLOW_LIST_WINDOW_SECONDS = 600
rate_limit_follow_list_per_ip = rate_limit_per_ip(
    "follow_list",
    lambda: settings.follow_list_ip_rate_limit_per_10_minutes,
    FOLLOW_LIST_WINDOW_SECONDS,
)


async def validate_follow_list_allowed(observer_pubkey: str) -> None:
    await _enforce_window(
        f"rate_limit:follow_list_observer:{observer_pubkey}",
        settings.follow_list_observer_rate_limit_per_10_minutes,
        FOLLOW_LIST_WINDOW_SECONDS,
    )


# Generous enough for the pending-checkout poll (every few seconds), tight
# enough that nobody hammers Flash on our credentials through us.
REFRESH_RATE_LIMIT = 12
REFRESH_WINDOW_SECONDS = 60


async def validate_subscription_refresh_allowed(pubkey: str) -> None:
    await _enforce_window(
        f"rate_limit:billing_refresh:{pubkey}",
        REFRESH_RATE_LIMIT,
        REFRESH_WINDOW_SECONDS,
    )


# An operator clicking through a report, not a poll — and every click spends our
# Flash quota on our credentials, so a stuck menu can't become an incident.
FLASH_RECORD_RATE_LIMIT = 30
FLASH_RECORD_WINDOW_SECONDS = 60


async def validate_flash_record_read_allowed(operator_pubkey: str) -> None:
    await _enforce_window(
        f"rate_limit:billing_flash_record:{operator_pubkey}",
        FLASH_RECORD_RATE_LIMIT,
        FLASH_RECORD_WINDOW_SECONDS,
    )


# Room for a real back-and-forth inside one sitting; the open-ticket cap bounds
# how many threads exist, nothing else bounds how much is written into them.
SUPPORT_MESSAGE_RATE_LIMIT = 20
SUPPORT_MESSAGE_WINDOW_SECONDS = 60


async def validate_support_message_allowed(pubkey: str) -> None:
    await _enforce_window(
        f"rate_limit:support_message:{pubkey}",
        SUPPORT_MESSAGE_RATE_LIMIT,
        SUPPORT_MESSAGE_WINDOW_SECONDS,
    )


# The MCP's OAuth endpoints (ADR public-mcp/0001 D10): unauthenticated, so per
# IP and never per pubkey; one bucket per endpoint, one setting for all.
def rate_limit_oauth(endpoint: str) -> Callable[[Request], Awaitable[None]]:
    return rate_limit_per_ip(
        f"oauth_{endpoint}", lambda: settings.oauth_rate_limit_per_minute, 60
    )


# A grant refreshes about once an hour; this many a minute is a client in a
# loop, which shouldn't spend the shared per-IP budget of its app's users.
MCP_REFRESH_PER_GRANT_LIMIT = 10
MCP_WINDOW_SECONDS = 60


async def validate_mcp_refresh_allowed(grant_id: str) -> None:
    await _enforce_window(
        f"rate_limit:oauth_refresh:{grant_id}",
        MCP_REFRESH_PER_GRANT_LIMIT,
        MCP_WINDOW_SECONDS,
    )


async def validate_mcp_call_allowed(pubkey: str) -> None:
    """Per signed-in person, every app and grant together: borrowing someone's
    token spends their budget, not everyone's."""
    await _enforce_window(
        f"rate_limit:mcp:{pubkey}",
        settings.mcp_rate_limit_per_minute,
        MCP_WINDOW_SECONDS,
    )


async def validate_ai_reader_call_allowed(pubkey: str) -> None:
    """A signed-in reader's chat calls to the AI gateway, per minute, across
    replicas (ADR ai-gateway/0002 D6). The bucket is named by a digest of the
    pubkey, since `_enforce_window` logs bucket keys."""
    digest = hashlib.sha256(pubkey.encode()).hexdigest()[:32]
    await _enforce_window(
        f"rate_limit:ai_reader:{digest}",
        settings.ai_gateway_reader_calls_per_minute,
        AI_READER_WINDOW_SECONDS,
    )


# Registration makes a stored row anyone can ask for: per IP, per hour.
rate_limit_oauth_register = rate_limit_per_ip(
    "oauth_register_hour", lambda: settings.oauth_register_rate_limit_per_hour, 3600
)


async def validate_client_document_fetch_allowed(ip_address: str) -> None:
    """A client metadata document fetched (a cache miss at /oauth/authorize):
    an outbound request and a cached entry, per IP, per minute."""
    await validate_rate_limit(
        ip_address,
        RateLimitPolicy(
            "oauth_document_fetch",
            settings.oauth_client_document_fetches_per_minute,
            60,
        ),
    )


# The Assistant's AI keys: a person editing a list on one screen, not a poll.
# Per pubkey, as the other authenticated per-account throttles; every call reads
# the Assistant's outbox relays, and a POST also publishes to them.
AGENT_KEYS_RATE_LIMIT = 30
AGENT_KEYS_WINDOW_SECONDS = 60


async def validate_agent_keys_allowed(pubkey: str) -> None:
    await _enforce_window(
        f"rate_limit:assistant_agent_keys:{pubkey}",
        AGENT_KEYS_RATE_LIMIT,
        AGENT_KEYS_WINDOW_SECONDS,
    )
