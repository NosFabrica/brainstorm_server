"""Caller keys (ADR ai-gateway/0001 D2): who may call `/ai/v1`.

A caller presents `Authorization: Bearer <key>`, one of AI_GATEWAY_CALLER_KEYS'
keys. Every configured key is compared, in constant time, with no early exit;
the matching entry's name goes on `request.state.ai_caller` and in the ledger.
No JWT and no NIP-98: the gateway is for services, which name the reader in the
body's `user`.
"""

from __future__ import annotations

import hmac

from fastapi import HTTPException, Request, status

from app.core.config import parse_caller_keys, settings

_REFUSAL = "A caller key is required."


def _refused() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_REFUSAL,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def verify_ai_caller(request: Request) -> None:
    scheme, _, presented = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise _refused()
    given = presented.encode("utf-8", "surrogateescape")
    name: str | None = None
    for entry_name, key in parse_caller_keys(settings.ai_gateway_caller_keys):
        if hmac.compare_digest(given, key.encode()) and name is None:
            name = entry_name
    if name is None:
        raise _refused()
    request.state.ai_caller = name
