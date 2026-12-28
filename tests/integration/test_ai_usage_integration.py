"""The AI gateway's ledger on a real PostgreSQL (stories/ai-gateway/1; I1-I7
from its test plan): the migration's columns, `used`'s sum and window, the page
order, the advisory lock serializing a reader's admissions, and `admit` ->
`settle` end to end. Rows are scoped to fresh pubkeys and policies, and
removed."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from nostr_sdk import Keys
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import db_session, engine
from app.db_models import (
    AiAdmission,
    AiUsage,
    AiUsageStatus,
    BrainstormNsec,
    Scheduling,
)
from app.repos import ai_usage_repo
from app.repos.brainstorm_nsec import (
    get_default_scheduling_on_db,
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
)
from app.services import ai_quota
from app.services.ai_metering import Charge
from app.utils.datetimes import utc_now

pytestmark = pytest.mark.integration

WINDOW = 86_400


def _pubkey() -> str:
    return Keys.generate().public_key().to_hex()


def _run(body: Callable[..., Awaitable[Any]], *, limit: int | None = 100) -> Any:
    """`body(pubkey, policy_id)` for a fresh reader assigned a fresh Policy."""

    async def wrapped() -> Any:
        await engine.dispose()
        pubkey = _pubkey()
        async with db_session() as db:
            await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
            policy = Scheduling(
                name=f"ai {pubkey[:8]}",
                schedule_interval_seconds=60,
                ai_token_limit=limit,
                ai_token_window_seconds=WINDOW,
            )
            db.add(policy)
            await db.flush()
            policy_id = policy.id
            await db.execute(
                update(BrainstormNsec)
                .where(BrainstormNsec.pubkey == pubkey)
                .values(scheduling_id=policy_id)
            )
        try:
            return await body(pubkey, policy_id)
        finally:
            async with db_session() as db:
                await db.execute(delete(AiUsage).where(AiUsage.pubkey == pubkey))
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == pubkey)
                )
                await db.execute(delete(Scheduling).where(Scheduling.id == policy_id))
            await engine.dispose()

    return asyncio.run(wrapped())


async def _row(pubkey: str, **values: Any) -> int:
    defaults: dict[str, Any] = {
        "pubkey": pubkey,
        "caller": "observer",
        "model": "brainstorm-observer",
        "admission": AiAdmission.UNDER_LIMIT.value,
        "status": AiUsageStatus.ANSWERED.value,
        "reserved_tokens": 500,
        "charged_tokens": 0,
        "estimated": False,
        "started_at": utc_now(),
    }
    defaults.update(values)
    async with db_session() as db:
        row = AiUsage(**defaults)
        db.add(row)
        await db.flush()
        return int(row.id)


async def _admit(
    pubkey: str, reserved: int = 150, caller: str = "observer"
) -> ai_quota.Admitted:
    return await ai_quota.admit(
        pubkey=pubkey,
        caller=caller,
        model="brainstorm-observer",
        reserved_tokens=reserved,
    )


def test_used_counts_charged_settled_and_reserved_in_flight_inside_the_window():  # I1
    async def body(pubkey: str, _policy: int) -> None:
        now = utc_now()
        inside = now - timedelta(hours=1)
        await _row(pubkey, status="answered", charged_tokens=30, started_at=inside)
        await _row(pubkey, status="in_flight", reserved_tokens=200, charged_tokens=None)
        await _row(
            pubkey, status="refused_upstream", charged_tokens=0, started_at=inside
        )
        await _row(pubkey, status="cut_short", charged_tokens=7, estimated=True)
        await _row(
            pubkey,
            status="answered",
            charged_tokens=1000,
            started_at=now - timedelta(seconds=WINDOW + 60),
        )
        await _row(_other := _pubkey(), status="answered", charged_tokens=5000)
        try:
            async with db_session() as db:
                rows = await ai_usage_repo.counted_rows_since_on_db(
                    db, pubkey, now - timedelta(seconds=WINDOW)
                )
                summary = await ai_quota.usage_summary(db, pubkey)
            assert [amount for _, amount in rows] == [30, 0, 200, 7]
            assert summary.used_tokens == 30 + 200 + 0 + 7
            assert summary.limit_tokens == 100
            assert summary.resets_at is not None  # 237 >= 100
        finally:
            async with db_session() as db:
                await db.execute(delete(AiUsage).where(AiUsage.pubkey == _other))

    _run(body)


def test_a_reader_without_a_row_is_metered_on_the_default_policy():  # I2
    async def wrapped() -> None:
        await engine.dispose()
        pubkey = _pubkey()  # no brainstorm_nsec row at all
        async with db_session() as db:
            default = await get_default_scheduling_on_db(db)
            assert default is not None, "the local database needs a default Policy"
            before = (default.id, default.ai_token_limit)
            default.ai_token_limit = 0
        try:
            with pytest.raises(ai_quota.QuotaRefused) as refused:
                await _admit(pubkey)
            assert refused.value.limit == 0
            async with db_session() as db:
                summary = await ai_quota.usage_summary(db, pubkey)
            assert summary.limit_tokens == 0 and summary.policy == default.name
        finally:
            async with db_session() as db:
                await db.execute(
                    update(Scheduling)
                    .where(Scheduling.id == before[0])
                    .values(ai_token_limit=before[1])
                )
                await db.execute(delete(AiUsage).where(AiUsage.pubkey == pubkey))
            await engine.dispose()

    asyncio.run(wrapped())


def test_two_admissions_for_one_reader_are_serialized():  # I3
    async def body(pubkey: str, _policy: int) -> None:
        async with db_session() as first:
            # The first admission holds the reader's lock and reserves the whole
            # limit, but hasn't committed yet.
            await ai_usage_repo.lock_reader_for_admission_on_db(first, pubkey)
            await ai_usage_repo.insert_reservation_on_db(
                first,
                pubkey=pubkey,
                caller="observer",
                model="brainstorm-observer",
                admission=AiAdmission.UNDER_LIMIT,
                reserved_tokens=100,
                started_at=utc_now(),
            )
            second = asyncio.create_task(_admit(pubkey))
            await asyncio.sleep(1.0)
            assert not second.done(), "the second admission didn't wait on the lock"
            await first.commit()
        # Let through only now, it sees the first's reservation: 100 of 100.
        with pytest.raises(ai_quota.CallRunning):
            await second

    async def without_grace(pubkey: str, policy: int) -> None:
        # The first's row is an under_limit admission, so grace would admit
        # the second: turned off, to see the lock's effect plainly.
        saved = ai_quota.settings.ai_quota_grace_seconds
        ai_quota.settings.ai_quota_grace_seconds = 0
        try:
            await body(pubkey, policy)
        finally:
            ai_quota.settings.ai_quota_grace_seconds = saved

    _run(without_grace)


def test_a_grace_admission_follows_an_under_limit_one():  # I3, AC6 grace
    async def body(pubkey: str, _policy: int) -> None:
        first = await _admit(pubkey, reserved=150)  # 0 used: under the limit
        assert first.admission is AiAdmission.UNDER_LIMIT
        second = await _admit(pubkey, reserved=150)  # 150 used, within grace
        assert second.admission is AiAdmission.GRACE
        async with db_session() as db:
            # Only grace rows inside the grace window: no further grace.
            await db.execute(
                update(AiUsage)
                .where(AiUsage.id == first.usage_id)
                .values(started_at=utc_now() - timedelta(hours=2))
            )
        with pytest.raises(ai_quota.QuotaRefused):
            await _admit(pubkey)

    _run(body)


def test_admit_then_settle_round_trip():  # I4
    async def body(pubkey: str, _policy: int) -> None:
        admitted = await _admit(pubkey, reserved=150)
        async with db_session() as db:
            row = await db.get(AiUsage, admitted.usage_id)
            assert row is not None
            assert row.status == "in_flight" and row.reserved_tokens == 150
            assert row.ended_at is None and row.charged_tokens is None
        await ai_quota.settle(
            admitted.usage_id,
            status=AiUsageStatus.ANSWERED,
            upstream_status=200,
            charge=Charge(40, 9, 49, False),
        )
        # A second settlement of the same row changes nothing.
        await ai_quota.settle(
            admitted.usage_id,
            status=AiUsageStatus.LEFT,
            upstream_status=200,
            charge=Charge(None, None, 999, True),
        )
        async with db_session() as db:
            row = await db.get(AiUsage, admitted.usage_id)
            assert row is not None
            assert (row.status, row.prompt_tokens, row.completion_tokens) == (
                "answered",
                40,
                9,
            )
            assert row.charged_tokens == 49 and row.estimated is False
            assert row.upstream_status == 200 and row.ended_at is not None
            assert row.admission == "under_limit" and row.caller == "observer"
            rows = await ai_usage_repo.counted_rows_since_on_db(
                db, pubkey, utc_now() - timedelta(seconds=WINDOW)
            )
            assert sum(amount for _, amount in rows) == 49

    _run(body)


def test_migration_adds_columns_with_existing_policies_uncapped():  # I5
    async def wrapped() -> None:
        await engine.dispose()
        name = f"pre-gateway {_pubkey()[:8]}"
        try:
            async with db_session() as db:
                # As a row written before the migration would be: neither column named.
                await db.execute(
                    text(
                        "INSERT INTO scheduling (name, schedule_interval_seconds, priority, "
                        "enabled, is_default, manual_quota_limit, "
                        "manual_quota_window_seconds, is_public, support_included) "
                        "VALUES (:name, 60, 0, true, false, 20, 604800, false, false)"
                    ),
                    {"name": name},
                )
                limit, window = (
                    await db.execute(
                        select(
                            Scheduling.ai_token_limit,
                            Scheduling.ai_token_window_seconds,
                        ).where(Scheduling.name == name)
                    )
                ).one()
                columns = {
                    row[0]: (row[1], row[2])
                    for row in (
                        await db.execute(
                            text(
                                "SELECT column_name, is_nullable, data_type FROM "
                                "information_schema.columns WHERE table_name = 'scheduling' "
                                "AND column_name LIKE 'ai_token%'"
                            )
                        )
                    ).all()
                }
                indexes = {
                    row[0]
                    for row in (
                        await db.execute(
                            text(
                                "SELECT indexname FROM pg_indexes WHERE tablename = 'ai_usage'"
                            )
                        )
                    ).all()
                }
            assert (limit, window) == (None, 2_592_000)
            assert columns == {
                "ai_token_limit": ("YES", "integer"),
                "ai_token_window_seconds": ("NO", "integer"),
            }
            assert "ix_ai_usage_pubkey_started_at" in indexes
        finally:
            async with db_session() as db:
                await db.execute(delete(Scheduling).where(Scheduling.name == name))
            await engine.dispose()

    asyncio.run(wrapped())


def test_usage_page_is_newest_first():  # I6
    async def body(pubkey: str, _policy: int) -> None:
        now = utc_now()
        old = await _row(pubkey, started_at=now - timedelta(hours=3))
        new = await _row(pubkey, started_at=now - timedelta(minutes=5))
        middle = await _row(pubkey, started_at=now - timedelta(hours=1))
        tied_a = await _row(pubkey, started_at=now - timedelta(hours=2))
        tied_b = await _row(pubkey, started_at=now - timedelta(hours=2))
        async with db_session() as db:
            ids = (
                (await db.execute(ai_usage_repo.build_usage_page_stmt(pubkey)))
                .scalars()
                .all()
            )
        assert [r.id for r in ids] == [new, middle, tied_b, tied_a, old]

    _run(body)


def test_admit_against_an_unreachable_database_is_unavailable(monkeypatch):  # I7
    closed = create_async_engine(
        "postgresql+asyncpg://u:p@127.0.0.1:1/test",
        connect_args={"timeout": 5},
    )
    factory = async_sessionmaker(bind=closed, expire_on_commit=False)

    @asynccontextmanager
    async def unreachable_session():
        async with factory() as session:
            yield session

    monkeypatch.setattr(ai_quota, "db_session", unreachable_session)

    async def run() -> None:
        try:
            with pytest.raises(ai_quota.AiUsageUnavailable):
                await _admit(_pubkey())
            async with factory() as db:
                with pytest.raises(ai_quota.AiUsageUnavailable):
                    await ai_quota.usage_summary(db, _pubkey())
            # A settlement against it is logged, never raised.
            await ai_quota.settle(
                1,
                status=AiUsageStatus.ANSWERED,
                upstream_status=200,
                charge=Charge(1, 1, 2, False),
            )
        finally:
            await closed.dispose()

    asyncio.run(run())


def test_a_running_call_holds_the_next_back_only_till_it_settles():  # I8 (story 3)
    async def body(pubkey: str, policy_id: int) -> None:
        await _row(pubkey, charged_tokens=70)
        running = await _admit(pubkey, reserved=40, caller="reader")
        with pytest.raises(ai_quota.CallRunning):
            await _admit(pubkey, caller="reader")
        # One in flight past the longest call is lost: its reservation counts.
        async with db_session() as db:
            await db.execute(
                update(AiUsage)
                .where(AiUsage.id == running.usage_id)
                .values(started_at=utc_now() - timedelta(minutes=36))
            )
        with pytest.raises(ai_quota.QuotaRefused):
            await _admit(pubkey, caller="reader")
        await ai_quota.settle(
            running.usage_id,
            status=AiUsageStatus.ANSWERED,
            upstream_status=200,
            charge=Charge(5, 5, 10, False),
        )
        assert (
            await _admit(pubkey, caller="reader")
        ).admission is AiAdmission.UNDER_LIMIT

    _run(body)
