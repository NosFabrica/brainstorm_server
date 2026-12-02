"""Every route an app or router serves, included routers flattened."""

from typing import Any

from fastapi.routing import iter_route_contexts


def routes_of(owner: Any) -> list[Any]:
    return list(iter_route_contexts(owner.routes))
