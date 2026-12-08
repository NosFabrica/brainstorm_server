"""The graph's schema: every constraint and index this server needs.

Neo4j has no migration tool here. The schema is declared once, below, and
`ensure_schema` creates whatever is missing; each statement is a no-op when its
constraint or index already exists. It runs when the ingest consumer starts, so
a rebuilt or restored store gets its schema back without a manual step.
"""

from dataclasses import dataclass

from neo4j import AsyncSession as AsyncNeoSession


@dataclass(frozen=True)
class SchemaItem:
    name: str
    cypher: str


SCHEMA: tuple[SchemaItem, ...] = (
    SchemaItem(
        "nostr_user_pubkey",
        "CREATE CONSTRAINT nostr_user_pubkey IF NOT EXISTS"
        " FOR (u:NostrUser) REQUIRE u.pubkey IS UNIQUE",
    ),
    SchemaItem(
        "nostr_user_user_id",
        "CREATE CONSTRAINT nostr_user_user_id IF NOT EXISTS"
        " FOR (u:NostrUser) REQUIRE u.user_id IS UNIQUE",
    ),
    # Temporary: lets the worker read penalised NIP-05 statuses without one
    # property read per reached user while score properties are still on the
    # nodes. Drop it once they are gone.
    SchemaItem(
        "nostr_user_nip05_status",
        "CREATE INDEX nostr_user_nip05_status IF NOT EXISTS"
        " FOR (u:NostrUser) ON (u.nip05_status)",
    ),
)


async def ensure_schema(session: AsyncNeoSession) -> list[str]:
    """Create what is missing; returns the names ensured."""
    for item in SCHEMA:
        await session.run(item.cypher)
    return [item.name for item in SCHEMA]
