"""Account labels against Postgres: who may confirm what, that an admin's word
stands, and what a run is told (app/services/label_service.py)."""

import asyncio

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.repos.blocked_pubkey_repo import select_held_pubkeys_on_db
from app.schemas.label_schemas import AccountFinding, CampaignFinding
from app.services import label_service as labels

pytestmark = pytest.mark.integration

RING, ADMIN = "d:labels-test.example", "f" * 64
A, B, C, D = (f"{i:0>63}e" for i in (1, 2, 3, 4))
OURS = [A, B, C, D]
FACTS = {"confidence": 0.9, "evidence": "why", "scored": True}


async def _wipe():
    async with async_session_factory() as db:
        for sql in (
            "DELETE FROM account_label WHERE pubkey = ANY(:p)",
            "DELETE FROM account_label_history WHERE pubkey = ANY(:p) OR campaign = :c",
            "DELETE FROM label_campaign WHERE id = :c",
        ):
            await db.execute(
                text(sql),
                {k: v for k, v in (("p", OURS), ("c", RING)) if f":{k}" in sql},
            )
        await db.commit()


@pytest.fixture
def scenario(monkeypatch):
    def run(body):
        async def whole():
            await engine.dispose()
            await _wipe()
            try:
                await body()
            finally:
                await _wipe()
                await engine.dispose()

        asyncio.run(whole())

    monkeypatch.setattr(settings, "labels_enforce", True)
    monkeypatch.setattr(settings, "labels_public", True)
    return run


def _found(pubkey, label="scam", source="model", **more):
    return AccountFinding(pubkey=pubkey, label=label, source=source, **FACTS, **more)


def _ring(accounts=2):
    return CampaignFinding(
        id=RING, label="scam", bot=False, evidence="why", accounts=accounts, examples=[]
    )


async def _held(observer="nobody"):
    async with async_session_factory() as db:
        return await select_held_pubkeys_on_db(db, observer) & set(OURS)


async def _public(*pubkeys):
    return [(s.label, s.bot) for s in await labels.check_labels(list(pubkeys))]


def test_a_finding_does_nothing_until_an_admin_confirms_it(scenario, monkeypatch):
    async def body():
        await labels.record_accounts([_found(A), _found(B, "impersonation", copies=C)])
        assert await _held() == set()
        assert await _public(A, B) == [(None, False)] * 2

        await labels.decide_label(A, "scam", "confirmed", "seen", ADMIN)
        await labels.decide_label(B, "impersonation", "confirmed", None, ADMIN)
        assert await _held() == {A, B}
        assert await _public(A, B) == [("scam", False), ("impersonation", False)]
        assert (await labels.check_labels([B]))[0].copies == C

        assert await _held(observer=A) == {B}, "a run is never refused its own Observer"
        async with async_session_factory() as db:
            ingest = await select_held_pubkeys_on_db(db)
        assert not ingest & {A, B}, "their follows stay in the graph"

        monkeypatch.setattr(settings, "labels_enforce", False)
        monkeypatch.setattr(settings, "labels_public", False)
        assert await _held() == set()
        assert await _public(A) == [(None, False)]

    scenario(body)


def test_a_campaign_labels_its_accounts_once_confirmed_and_can_be_undone(scenario):
    async def body():
        ring = {"source": "campaign", "campaign": RING}
        assert await labels.record_campaigns([_ring()]) == 1
        assert await labels.record_campaigns([_ring(9)]) == 0
        await labels.record_accounts([_found(A, **ring)])
        assert await _held() == set()

        row = await labels.decide_campaign(RING, "confirmed", None, ADMIN)
        assert (row.accounts, row.state) == (9, "confirmed")
        await labels.record_accounts([_found(pk, **ring) for pk in (A, B, C)])
        assert await _held() == {A, B, C}

        # The admin's word on one account outlives the campaign and the service.
        await labels.decide_label(C, "scam", "rejected", "not them", ADMIN)
        await labels.record_accounts([_found(C, **ring)])
        assert await _held() == {A, B}

        await labels.decide_campaign(RING, "rejected", "wrong", ADMIN)
        assert await _held() == set()
        await labels.record_accounts([_found(D, **ring)])
        assert await _held() == set()
        await labels.decide_campaign(RING, "confirmed", None, ADMIN)
        assert await _held() == {A, B, D}
        states = [(h.state, h.by) for h in await labels.label_history(A)]
        assert states[0] == ("confirmed", ADMIN) and len(states) == 6

    scenario(body)


def test_bot_stands_alone_spam_lapses_and_private_is_never_told(scenario):
    async def body():
        private = AccountFinding(pubkey=D, label="private")
        await labels.record_accounts(
            [_found(A, "bot"), _found(B, "spam"), _found(C, "bot", "rules"), private]
        )
        await labels.decide_label(B, "spam", "confirmed", None, ADMIN)
        await labels.decide_label(D, "private", "confirmed", None, ADMIN)
        assert await _public(A, B, C, D) == [
            (None, True),
            (None, False),
            (None, False),
            (None, False),
        ]
        assert await _held() == set(), "spam and private don't zero"
        async with async_session_factory() as db:
            lapses = await db.execute(
                text("SELECT expires_at > now() FROM account_label WHERE pubkey = :p"),
                {"p": B},
            )
            assert lapses.scalar_one() is True

    scenario(body)


def test_an_appeal_waits_for_an_admin(scenario):
    async def body():
        await labels.record_accounts([_found(A)])
        assert await labels.appeal(A, "it isn't") is False, "nobody was told yet"
        await labels.decide_label(A, "scam", "confirmed", None, ADMIN)
        before = (await labels.label_summary()).appeals
        assert await labels.appeal(A, "it isn't") is True
        assert (await labels.label_summary()).appeals == before + 1
        assert await _held() == {A}, "it stands meanwhile"
        row = await labels.decide_label(A, "scam", "rejected", "they're right", ADMIN)
        assert (row.appeal, row.appealed_at) == ("it isn't", None)
        assert await _held() == set()

    scenario(body)
