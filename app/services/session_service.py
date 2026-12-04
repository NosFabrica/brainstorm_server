"""Session versions: bumping a user's version revokes every session token minted
before, and ends every MCP grant (ADR public-mcp/0001 D5)."""

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.repos.brainstorm_nsec import bump_session_version_on_db
from app.repos.mcp_oauth_repo import end_mcp_grants_for_pubkey_on_db
from app.repos.session_version_repo import (
    cache_session_version,
    read_session_version_on_db,
)
from app.utils.datetimes import utc_now


async def current_session_version(db: AsyncDBSession, pubkey: str) -> int:
    return await read_session_version_on_db(db, pubkey)


async def revoke_sessions(db: AsyncDBSession, pubkey: str) -> int | None:
    """Bump the user's version. None when the user is unknown; their MCP grants
    end either way."""
    version = await bump_session_version_on_db(db, pubkey)
    # In the same transaction: an app connected as them is signed out too, even
    # without an account row (a grant needs none). The MCP verifier also
    # refuses a grant older than the version, as a backstop.
    await end_mcp_grants_for_pubkey_on_db(db, pubkey, "sessions_revoked", utc_now())
    # Commit first: a cached bump that rolled back would leave the cache ahead of the DB.
    await db.commit()
    if version is None:
        return None
    await cache_session_version(pubkey, version)
    return version
