from neo4j import AsyncSession as AsyncNeoSession

from app.core.database import db_session
from app.core.loggr import loggr
from app.repos import graph_members
from app.repos.event_tagging_repo import (
    upsert_event_tagging_on_db,
    upsert_tagging_header_on_db,
)
from app.repos.tagging_repo import upsert_tag_element_on_db, upsert_user_tagging_on_db
from app.repos.user_id_repo import ids_for
from app.services.compromised_authors import compromised_authors
from app.services.designation_service import DESIGNATION_KIND, parse_designated_pubkeys
from app.services.house_answers import forget_subjects
from app.services.report_graph_service import (
    diff_author_targets,
    extract_report_targets,
    surviving_report_targets,
)
from app.services.report_relay_service import fetch_author_user_reports
from app.services.tagging_parse import (
    TAGGING_KIND,
    parse_event_tagging,
    parse_tag_element,
    parse_tagging_header,
    parse_user_tagging,
)
from app.utils.nostr import p_tag_pubkeys

BATCH_SIZE = 100  # Adjust as needed

logger = loggr.get_logger(__name__)


async def _write(session: AsyncNeoSession, cypher: str, **params):
    """Run one write query as a managed transaction, so the driver retries it on transient
    errors such as `DeadlockDetected` (the GrapeRank write-back locks the same nodes).
    """

    async def work(tx):
        result = await tx.run(cypher, **params)
        return await result.single()

    return await session.execute_write(work)


# What a compromised key publishes about others is not recorded: whoever holds it
# now isn't who earned its reputation (app/services/compromised_service.py).
RELATIONSHIP_KINDS = frozenset({3, 10000, 1984, 5, DESIGNATION_KIND})


class UserIdMismatch(RuntimeError):
    """A node already holds a user_id other than the one the table gives its pubkey."""


async def _user_ids(publisher: str, targets: list[str]) -> dict[str, int]:
    """The ids for an event's author and targets, committed before any graph write."""
    return await ids_for([publisher, *targets])


def _set_id_if_none(node: str, value: str) -> str:
    # Never overwritten, and no write lock on a node that already has one.
    return (
        f"FOREACH (_ IN CASE WHEN {node}.user_id IS NULL THEN [1] ELSE [] END"
        f" | SET {node}.user_id = {value})"
    )


def _merge_with_ids_cypher(rel: str) -> str:
    return f"""
    MERGE (pub:NostrUser {{pubkey: $publisher}})
    {_set_id_if_none("pub", "$publisher_id")}
    WITH pub
    UNWIND $targets AS row
        MERGE (t:NostrUser {{pubkey: row.pubkey}})
        {_set_id_if_none("t", "row.user_id")}
        MERGE (pub)-[:{rel}]->(t)
    WITH pub, collect(CASE WHEN t.user_id <> row.user_id THEN t.pubkey END) AS wrong
    RETURN wrong + CASE WHEN pub.user_id <> $publisher_id THEN [pub.pubkey] ELSE [] END
        AS mismatched
    """


def _raise_on_mismatch(record) -> None:
    mismatched = record["mismatched"] if record else []
    if mismatched:
        raise UserIdMismatch(
            f"{len(mismatched)} nodes hold another user_id: {mismatched[:5]}"
        )


async def _write_with_ids(
    session: AsyncNeoSession,
    rel: str,
    publisher: str,
    targets: list[str],
    ids: dict[str, int],
):
    """Merge the author, the targets and their `rel` edges, giving each node its
    id. A node holding a different id fails the event: the transaction rolls back."""
    cypher = _merge_with_ids_cypher(rel)
    rows = [{"pubkey": pk, "user_id": ids[pk]} for pk in targets]

    async def work(tx):
        result = await tx.run(
            cypher,
            publisher=publisher,
            publisher_id=ids[publisher],
            targets=rows,
        )
        _raise_on_mismatch(await result.single())

    try:
        await session.execute_write(work)
    except UserIdMismatch as exc:
        logger.error("event from %s not applied: %s", publisher, exc)
        raise


async def process_strfry_event(session: AsyncNeoSession, event: dict):
    kind = event.get("kind")

    if (
        kind in RELATIONSHIP_KINDS
        and event.get("pubkey") in await compromised_authors()
    ):
        logger.info(f"ignoring kind {kind} from compromised key {event.get('pubkey')}")
        return

    if kind == 3:
        # logger.info("Consuming event of kind 3")
        return await process_event_kind_3(session, event)

    if kind == 10000:
        # logger.info("Consuming event of kind 10000")
        return await process_event_kind_10000(session, event)

    if kind == 1984:
        # logger.info("Consuming event of kind 1984")
        return await process_event_kind_1984(session, event)

    if kind == 5:
        # logger.info("Consuming event of kind 5")
        return await process_event_kind_5(session, event)

    if kind == DESIGNATION_KIND:
        return await process_event_kind_10040(session, event)

    if kind == TAGGING_KIND:
        # Tag elements and taggings are both kind 39999, told apart by `z`.
        return await process_event_kind_39999(event)


async def process_event_kind_1984(session: AsyncNeoSession, event: dict):
    publisher = event["pubkey"]
    reported_pubkeys = extract_report_targets(event)

    if not reported_pubkeys:
        return

    ids = await _user_ids(publisher, reported_pubkeys)
    await _write_with_ids(session, "REPORTS", publisher, reported_pubkeys, ids)
    graph_members.report_edges.add(
        ids[publisher], [ids[pubkey] for pubkey in reported_pubkeys]
    )
    forget_subjects([publisher, *reported_pubkeys])


# A list replaces its author's edges only if it is newer than the one they came from. The
# bookkeeping names are graph-streamer's (its `GraphRules` / `Neo4jGraph`): both apply the
# same rule to the same properties, so either can take over from the other.
LIST_KINDS = {
    3: ("FOLLOWS", "follows"),
    10000: ("MUTES", "mutes"),
    DESIGNATION_KIND: ("DESIGNATES", "designations"),
}


def is_newer(event_id: str, created_at: int, head_id, head_at) -> bool:
    """NIP-01: the newer list wins; on the same second, the lower id.
    The same event is not newer."""
    if head_id is None or head_at is None:
        return True
    return created_at > head_at or (created_at == head_at and event_id < head_id)


class _Overtaken(Exception):
    """A newer list landed while this one created its author's node: roll back."""


async def _head(run, publisher: str, prop: str, lock: bool = False) -> tuple:
    # In a transaction the read takes the author's write lock, held to commit, so a
    # second writer's check waits for this one's write instead of racing it.
    take = (
        "FOREACH (_ IN CASE WHEN pub IS NULL THEN [] ELSE [1] END"
        " | SET pub._lock = true REMOVE pub._lock) "
        if lock
        else ""
    )
    result = await run(
        f"OPTIONAL MATCH (pub:NostrUser {{pubkey: $publisher}}) {take}"
        f"RETURN pub.{prop}_event AS id, pub.{prop}_at AS at",
        publisher=publisher,
    )
    record = await result.single()
    return (record.get("id"), record.get("at")) if record else (None, None)


def _forget_list(publisher: str) -> None:
    """Drop what this process holds of the author's list."""
    graph_members.forget_author(publisher)
    forget_subjects([publisher])


async def replace_list(
    session: AsyncNeoSession,
    kind: int,
    event: dict,
    targets: list[str],
) -> bool:
    """Replace the author's edges of the event's list kind with `targets` and record the event
    as their source, in one transaction. Skipped (False) unless the event is newer than the
    recorded one. An empty list removes the edges; an author with no node gets none."""
    edge, prop = LIST_KINDS[kind]
    publisher = event["pubkey"]
    event_id = event["id"]
    created_at = int(event["created_at"])

    # Checked before asking for ids, so a stale list commits none.
    recorded = await _head(session.run, publisher, prop)
    if not is_newer(event_id, created_at, *recorded):
        # Another process may have written this very event: what is held here is older.
        if recorded[0] == event_id:
            _forget_list(publisher)
        return False
    ids = await _user_ids(publisher, targets) if targets else {}

    async def work(tx) -> bool:
        head = await _head(tx.run, publisher, prop, lock=True)
        if not is_newer(event_id, created_at, *head):
            return False
        if targets:
            result = await tx.run(
                _merge_with_ids_cypher(edge),
                publisher=publisher,
                publisher_id=ids[publisher],
                targets=[{"pubkey": pk, "user_id": ids[pk]} for pk in targets],
            )
            _raise_on_mismatch(await result.single())
            # No node to lock before the merge: another writer may have created it first.
            if head == (None, None) and not is_newer(
                event_id, created_at, *await _head(tx.run, publisher, prop, lock=True)
            ):
                raise _Overtaken
        result = await tx.run(
            f"MATCH (:NostrUser {{pubkey: $publisher}})-[r:{edge}]->(t:NostrUser) "
            "WHERE NOT t.pubkey IN $targets DELETE r",
            publisher=publisher,
            targets=targets,
        )
        await result.single()
        result = await tx.run(
            f"MATCH (pub:NostrUser {{pubkey: $publisher}}) "
            f"SET pub.{prop}_event = $event_id, pub.{prop}_at = $created_at",
            publisher=publisher,
            event_id=event_id,
            created_at=created_at,
        )
        await result.single()
        return True

    try:
        applied = await session.execute_write(work)
    except _Overtaken:
        applied = False
    except UserIdMismatch as exc:
        logger.error("event from %s not applied: %s", publisher, exc)
        raise
    _forget_list(publisher)
    if not applied:
        logger.debug(
            "kind %s from %s not newer than the graph's; skipped", kind, publisher
        )
    return applied


async def process_event_kind_10000(session: AsyncNeoSession, event: dict) -> bool:
    return await replace_list(
        session, 10000, event, p_tag_pubkeys(event.get("tags", []))
    )


async def process_event_kind_3(session: AsyncNeoSession, event: dict) -> bool:
    return await replace_list(session, 3, event, p_tag_pubkeys(event.get("tags", [])))


async def process_event_kind_10040(session: AsyncNeoSession, event: dict) -> bool:
    """A kind-10040 replaces its author's `DESIGNATES` edges.

    Only the public designation rows count — entries encrypted into the content
    need the author's key. Any assertion kind counts (`30382:rank`, `30392`, …):
    the edge says "I trust this key to publish assertions for me".
    """
    tags = [t for t in event.get("tags") or [] if isinstance(t, list)]
    return await replace_list(
        session,
        DESIGNATION_KIND,
        event,
        parse_designated_pubkeys(tags, event["pubkey"]),
    )


async def _current_report_targets(session: AsyncNeoSession, author: str) -> set[str]:
    cypher = """
    OPTIONAL MATCH (pub:NostrUser {pubkey: $author})-[:REPORTS]->(t:NostrUser)
    RETURN collect(t.pubkey) AS targets
    """
    result = await session.run(cypher, author=author)
    record = await result.single()
    return set(record["targets"]) if record else set()


async def process_event_kind_5(session: AsyncNeoSession, event: dict):
    """NIP-09 deletion: reconcile the author's report edges against the relay.

    strfry purges the retracted 1984 before this kind-5 reaches us and the purge
    emits no message, so we recompute from what the author *still* reports rather
    than applying the deletion. See app/message_queue_tasks/CLAUDE.md.
    """
    author = event["pubkey"]

    # Cheap indexed read before the network round-trip: hold no report edges for
    # this author and their deletion can't remove anything. Only 0.76% of users
    # have any, so this is what keeps recomputes rare.
    current = await _current_report_targets(session, author)
    if not current:
        return

    reports = await fetch_author_user_reports(author)
    if reports is None:
        return  # relay unreadable/truncated: leave the graph alone (see service)

    desired = surviving_report_targets(reports, author)
    diff = diff_author_targets(desired, current)

    if diff.to_remove:
        cut = await _write(
            session,
            """
            MATCH (pub:NostrUser {pubkey: $author})
            MATCH (t:NostrUser)
            WHERE t.pubkey IN $targets
            OPTIONAL MATCH (pub)-[r:REPORTS]->(t)
            DELETE r
            RETURN pub.user_id AS author_id,
                collect(coalesce(t.user_id, t.pubkey)) AS subjects
            """,
            author=author,
            targets=sorted(diff.to_remove),
        )
        if cut and cut["author_id"] is not None:
            graph_members.report_edges.remove(cut["author_id"], cut["subjects"])
        forget_subjects([author, *diff.to_remove])

    if diff.to_add:
        to_add = sorted(diff.to_add)
        ids = await _user_ids(author, to_add)
        await _write_with_ids(session, "REPORTS", author, to_add, ids)
        graph_members.report_edges.add(ids[author], [ids[pk] for pk in to_add])
        forget_subjects([author, *to_add])

    if diff:
        logger.info(
            "kind-5 report recompute for %s: +%d/-%d targets",
            author,
            len(diff.to_add),
            len(diff.to_remove),
        )


async def process_event_kind_39999(event: dict):
    """Persist a kind-39999 tag element, pubkey tagging, tagging header or event
    tagging.

    All four ride the same kind and are told apart by their `z` tags; an event
    matching none is foreign traffic and is dropped silently (kind 39999 is a
    general Decentralized-Lists item kind, so unrelated events legitimately
    arrive here). Malformed events are dropped the same way — a bad event must
    never stall the queue for the good ones behind it. Event taggings and
    headers: ADR `trusted-lists/0002` D6.
    """
    element = parse_tag_element(event)
    tagging = parse_user_tagging(event)
    header = parse_tagging_header(event)
    event_tagging = parse_event_tagging(event)
    if element is None and tagging is None and header is None and event_tagging is None:
        return

    async with db_session() as db:
        if element is not None:
            await upsert_tag_element_on_db(db, element)
        elif tagging is not None:
            await upsert_user_tagging_on_db(db, tagging)
        elif header is not None:
            await upsert_tagging_header_on_db(db, header)
        elif event_tagging is not None:
            await upsert_event_tagging_on_db(db, event_tagging)
