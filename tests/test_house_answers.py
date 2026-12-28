"""Only the House's answers are held, and never as anyone else's."""

import asyncio
from datetime import datetime

import pytest

from app.repos.user_repo import SubjectOverview
from app.schemas.schemas import PaginatedUserConnections, UserConnectionItem
from app.services import house_answers, user_service
from app.services.verified_cutoffs import VerifiedCutoffs
from app.utils.observer import default_observer_pubkey

HOUSE = default_observer_pubkey()
ALICE, BOB, SUBJECT, OTHER = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)
CUTOFFS = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.1)


class _Reads:
    """The graph reads behind `/overview` and `/connections`, answering with who
    asked, and the House's clock."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.written_at = datetime(2026, 1, 1)
        self.marked: frozenset[str] = frozenset()

    async def overview(self, _session, pubkey, observer, **_kwargs):
        self.asked.append((pubkey, observer))
        return SubjectOverview(
            influence=int(observer[0], 16) / 16,
            **dict.fromkeys(
                (
                    "following",
                    "muting",
                    "reporting",
                    "followed_by",
                    "muted_by",
                    "reported_by",
                ),
                len(self.asked),
            ),
            flagged_by_observer=False,
            flagged_count=0,
            tier=observer,
        )

    async def section(self, _session, *, pubkey, observer, **_kwargs):
        self.asked.append((pubkey, observer))
        return [], None, len(self.asked)


class _Driver:
    def session(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None


@pytest.fixture
def reads(monkeypatch) -> _Reads:
    fake = _Reads()

    async def written_at(_observer):
        return fake.written_at

    async def marked():
        return fake.marked

    house_answers.clear()
    monkeypatch.setattr(user_service, "neo4j_driver", _Driver())
    monkeypatch.setattr(user_service, "get_subject_overview", fake.overview)
    monkeypatch.setattr(user_service, "get_paginated_section_connections", fake.section)
    monkeypatch.setattr(user_service, "compromised_authors", marked)
    monkeypatch.setattr(house_answers, "observer_written_at", written_at)
    yield fake
    house_answers.clear()


async def _overview(observer: str, subject: str = SUBJECT, cutoffs=CUTOFFS, **kwargs):
    return await user_service.get_user_overview(
        subject,
        observer=observer,
        verified_line=cutoffs.verified_line,
        reporter_cutoff=cutoffs.reporter,
        **kwargs,
    )


def test_the_house_view_is_held_and_every_other_view_worked_out(reads):
    async def body():
        # Interleaved, over the same subject: each gets its own view, every time.
        for observer in (HOUSE, ALICE, BOB, HOUSE, ALICE, BOB, HOUSE):
            assert (await _overview(observer)).tier == observer
        asked = [observer for _, observer in reads.asked]
        assert asked == [HOUSE, ALICE, BOB, ALICE, BOB]

    asyncio.run(body())


def test_people_asking_at_once_each_get_their_own_view(reads):
    async def body():
        observers = [HOUSE, ALICE, BOB] * 5
        answers = await asyncio.gather(*(_overview(o) for o in observers))
        assert [answer.tier for answer in answers] == observers

    asyncio.run(body())


def test_a_new_run_or_other_cutoffs_or_another_question_is_a_new_answer(reads):
    async def body():
        await _overview(HOUSE)
        await _overview(HOUSE, subject=OTHER)
        await _overview(HOUSE, cutoffs=VerifiedCutoffs(0.5, 0.5, 0.5))
        await _overview(HOUSE, with_flagged_count=False)
        reads.written_at = datetime(2026, 1, 2)
        await _overview(HOUSE)
        assert len(reads.asked) == 5

    asyncio.run(body())


def test_every_connections_parameter_is_part_of_the_question(reads):
    async def body():
        base = dict(kind="followed_by", limit=50, order="desc")
        variants = [
            {},
            {"kind": "following"},
            {"limit": 20},
            {"cursor": user_service._encode_cursor(0.5, ALICE)},
            {"cursor": user_service._encode_cursor(0.5, BOB)},
            {"order": "asc"},
            {"tier": "high"},
            {"verified_only": True},
            {"with_total": True},
        ]
        for _ in range(2):
            for changed in variants:
                await user_service.get_user_connections(
                    SUBJECT, CUTOFFS, HOUSE, **{**base, **changed}
                )
        assert len(reads.asked) == len(variants)

    asyncio.run(body())


def test_forgetting_a_subject_drops_its_answers_only(reads):
    async def body():
        await _overview(HOUSE)
        await _overview(HOUSE, subject=OTHER)
        house_answers.forget_subjects([SUBJECT])
        await _overview(HOUSE)
        await _overview(HOUSE, subject=OTHER)
        assert [subject for subject, _ in reads.asked] == [SUBJECT, OTHER, SUBJECT]

    asyncio.run(body())


def test_a_page_weighs_its_rows():
    page = PaginatedUserConnections(items=[UserConnectionItem(pubkey=SUBJECT)] * 200)
    assert house_answers._answers._weigh(page) == 201
    assert house_answers._answers._weigh(object()) == 1


def test_a_key_marked_compromised_shows_in_a_held_answer(reads):
    async def body():
        assert (await _overview(HOUSE)).compromised is False
        reads.marked = frozenset({SUBJECT})
        assert (await _overview(HOUSE)).compromised is True
        assert len(reads.asked) == 1

    asyncio.run(body())
