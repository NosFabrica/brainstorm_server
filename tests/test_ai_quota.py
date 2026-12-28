"""The AI gateway's quota and metering (stories/ai-gateway/1; handles from its
test plan): the pure rules, then `admit` / `settle` with the ledger's repo
functions patched. No database."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy.exc
from fastapi import HTTPException

from app.core import database
from app.core.config import settings
from app.db_models import AiAdmission, AiUsageStatus
from app.repos import ai_usage_repo
from app.services import ai_quota
from app.services.ai_metering import (
    MAX_PARSED_BODY_BYTES,
    MAX_STREAM_LINE_BYTES,
    NOTHING,
    BodyMeter,
    Charge,
    StreamMeter,
    Usage,
    charge_for,
    estimate_tokens,
    read_usage,
)
from tests.ai_gateway_support import (
    READER,
    STORE_FAILURE_IDS,
    STORE_FAILURES,
    FakeDb,
    fake_db_session,
)

NOW = datetime(2026, 12, 15, 12, 0, 0)
WINDOW = 2_592_000

# --- AC6: the decision (pure) ------------------------------------------------------------


@pytest.mark.parametrize(
    "limit, used, grace, expected",
    [
        (None, 10**9, False, AiAdmission.UNCAPPED),
        (100, 99, False, AiAdmission.UNDER_LIMIT),
        (100, 100, False, None),
        (100, 150, False, None),
        (100, 150, True, AiAdmission.GRACE),
        (0, 0, False, None),
        (0, 0, True, None),
    ],
    ids=[
        "uncapped",
        "under",
        "at limit",
        "over",
        "grace inside window",
        "limit 0",
        "limit 0 with an old under_limit row",
    ],
)
def test_admission_decision(limit, used, grace, expected):  # U6
    """Grace after its window is the "over" case here: the window itself is
    `admit`'s lookup (test_admit_past_the_limit_looks_for_grace_in_its_window,
    and the integration test of a grace admission)."""
    decided = ai_quota.admission_decision(
        limit=limit, used=used, under_limit_within_grace=grace
    )
    assert decided is expected


# --- AC6: the reset time (pure) ----------------------------------------------------------


def test_reset_at_one_row():  # U6b
    rows = [(NOW - timedelta(days=3), 120)]
    assert ai_quota.reset_at(rows, limit=100, window_seconds=WINDOW) == rows[0][
        0
    ] + timedelta(seconds=WINDOW)


def test_reset_at_waits_for_enough_rows_to_leave():  # U6b
    first, second, third = (NOW - timedelta(days=d) for d in (20, 10, 1))
    rows = [(first, 40), (second, 40), (third, 40)]
    # 120 used, limit 50: the first two must leave (40 left is under 50).
    assert ai_quota.reset_at(
        rows, limit=50, window_seconds=WINDOW
    ) == second + timedelta(seconds=WINDOW)
    # Limit 10: all three must leave.
    assert ai_quota.reset_at(
        rows, limit=10, window_seconds=WINDOW
    ) == third + timedelta(seconds=WINDOW)


@pytest.mark.parametrize(
    "rows, limit",
    [([(NOW, 10)], 100), ([(NOW, 500)], None), ([(NOW, 500)], 0), ([], 100)],
    ids=["under the limit", "uncapped", "limit 0", "nothing used"],
)
def test_reset_at_is_none_when_nothing_will_reset(rows, limit):  # U6b, S9
    assert ai_quota.reset_at(rows, limit=limit, window_seconds=WINDOW) is None


@pytest.mark.parametrize(
    "seconds, expected", [(0.2, 1), (10.5, 11), (3600, 3600), (-5, 1)]
)
def test_retry_after_is_whole_seconds_at_least_one(seconds, expected):  # U6b
    refusal = ai_quota.QuotaRefused(
        limit=10,
        window_seconds=86400,
        resets_at=NOW + timedelta(seconds=seconds),
        now=NOW,
    )
    assert refusal.retry_after == expected


def test_refusal_detail_names_limit_window_and_reset():  # U6c
    refusal = ai_quota.QuotaRefused(
        limit=5000, window_seconds=86400, resets_at=NOW + timedelta(hours=2), now=NOW
    )
    assert refusal.detail == (
        "AI token limit reached: 5000 tokens per 1 day. "
        "Resets at 2026-12-15T14:00:00Z."
    )
    zero = ai_quota.QuotaRefused(
        limit=0, window_seconds=WINDOW, resets_at=None, now=NOW
    )
    assert zero.retry_after is None
    assert "isn't included" in zero.detail


# --- AC7: the reservation ------------------------------------------------------------------


@pytest.mark.parametrize(
    "characters, tokens", [(0, 0), (1, 1), (4, 1), (5, 2), (400, 100), (-3, 0)]
)
def test_estimate_is_four_characters_a_token_rounded_up(characters, tokens):
    assert estimate_tokens(characters) == tokens


def test_reservation_is_max_tokens_and_the_prompts_estimate():  # U7
    assert ai_quota.reservation_for(body_bytes=401, max_tokens=50) == 50 + 101


class Ledger:
    """The repo functions `admit` calls, as recorders over an in-memory
    reader: their Policy, what they've used, whether a grace row exists."""

    def __init__(self, monkeypatch, *, limit: int | None, used: int = 0) -> None:
        self.calls: list[str] = []
        self.policy = SimpleNamespace(
            ai_token_limit=limit, ai_token_window_seconds=WINDOW, name="Paid"
        )
        self.grace = False
        self.running = 0
        self.rows: list[tuple[datetime, int]] = [(NOW - timedelta(days=1), used)]
        self.inserted: list[dict[str, Any]] = []
        self.grace_since: list[datetime] = []
        self.grace_callers: list[str] = []
        self.settled: list[dict[str, Any]] = []
        self.db = FakeDb()
        commit = self.db.commit

        async def committing() -> None:
            self.calls.append("commit")
            await commit()

        self.db.commit = committing  # type: ignore[method-assign]
        monkeypatch.setattr(ai_quota, "db_session", fake_db_session(self.db))
        for name in (
            "lock_reader_for_admission_on_db",
            "get_scheduling_for_pubkey_on_db",
            "has_under_limit_admission_since_on_db",
            "counted_rows_since_on_db",
            "used_without_running_on_db",
            "insert_reservation_on_db",
            "settle_usage_on_db",
        ):
            monkeypatch.setattr(ai_quota, name, getattr(self, "_" + name))

    async def _lock_reader_for_admission_on_db(self, db, pubkey):
        self.calls.append("lock")

    async def _get_scheduling_for_pubkey_on_db(self, db, pubkey):
        self.calls.append("policy")
        return self.policy

    async def _has_under_limit_admission_since_on_db(self, db, pubkey, caller, since):
        self.calls.append("grace")
        self.grace_callers.append(caller)
        self.grace_since.append(since)
        return self.grace

    async def _counted_rows_since_on_db(self, db, pubkey, window_start):
        self.calls.append("rows")
        assert window_start == NOW - timedelta(seconds=WINDOW)
        return self.rows

    async def _used_without_running_on_db(
        self, db, pubkey, window_start, running_since
    ):
        self.calls.append("settled")
        assert window_start == NOW - timedelta(seconds=WINDOW)
        assert running_since == NOW - timedelta(minutes=35)
        return sum(amount for _, amount in self.rows) - self.running

    async def _insert_reservation_on_db(self, db, **kwargs):
        self.calls.append("insert")
        self.inserted.append(kwargs)
        return 42

    async def _settle_usage_on_db(self, db, usage_id, **kwargs):
        self.settled.append({"usage_id": usage_id, **kwargs})
        return True


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(ai_quota, "utc_now", lambda: NOW)


def admit(**changes: Any) -> ai_quota.Admitted:
    values: dict[str, Any] = {
        "pubkey": READER,
        "caller": "observer",
        "model": "brainstorm-observer",
        "reserved_tokens": 150,
    }
    values.update(changes)
    return asyncio.run(ai_quota.admit(**values))


def test_admit_locks_reads_decides_inserts_and_commits(monkeypatch, frozen):  # U7
    ledger = Ledger(monkeypatch, limit=1000, used=10)
    admitted = admit()
    assert admitted == ai_quota.Admitted(usage_id=42, admission=AiAdmission.UNDER_LIMIT)
    assert ledger.calls == ["lock", "policy", "rows", "insert", "commit"]
    assert ledger.inserted == [
        {
            "pubkey": READER,
            "caller": "observer",
            "model": "brainstorm-observer",
            "admission": AiAdmission.UNDER_LIMIT,
            "reserved_tokens": 150,
            "started_at": NOW,
        }
    ]


def test_admit_uncapped_reads_no_grace(monkeypatch, frozen):
    ledger = Ledger(monkeypatch, limit=None, used=10**9)
    assert admit().admission is AiAdmission.UNCAPPED
    assert "grace" not in ledger.calls


def test_admit_past_the_limit_looks_for_grace_in_its_window(monkeypatch, frozen):
    monkeypatch.setattr(settings, "ai_quota_grace_seconds", 600)
    ledger = Ledger(monkeypatch, limit=100, used=100)
    ledger.grace = True
    assert admit().admission is AiAdmission.GRACE
    assert ledger.grace_since == [NOW - timedelta(seconds=600)]
    assert ledger.grace_callers == ["observer"], "grace is the same caller's"
    assert ledger.calls[-2:] == ["insert", "commit"]


def test_a_reader_past_the_limit_gets_no_grace(monkeypatch, frozen):  # story 2 D9
    # A reader chatting would otherwise be admitted for the whole grace window
    # past their limit, at the reader rate: grace is for a service's print.
    monkeypatch.setattr(settings, "ai_quota_grace_seconds", 600)
    ledger = Ledger(monkeypatch, limit=100, used=100)
    ledger.grace = True
    with pytest.raises(ai_quota.QuotaRefused):
        admit(caller="reader")
    assert "grace" not in ledger.calls and "insert" not in ledger.calls


def test_a_refusal_inserts_nothing_and_says_when_it_resets(monkeypatch, frozen):
    ledger = Ledger(monkeypatch, limit=100, used=120)
    with pytest.raises(ai_quota.QuotaRefused) as refused:
        admit()
    assert refused.value.resets_at == ledger.rows[0][0] + timedelta(seconds=WINDOW)
    assert refused.value.limit == 100 and refused.value.window_seconds == WINDOW
    assert ledger.inserted == [] and "commit" not in ledger.calls


def test_over_the_limit_only_by_a_running_call_is_not_a_spent_quota(
    monkeypatch, frozen
):  # story 3 AC7
    ledger = Ledger(monkeypatch, limit=100, used=120)
    ledger.running = 40
    with pytest.raises(ai_quota.CallRunning):
        admit(caller="reader")
    assert ledger.inserted == [] and "commit" not in ledger.calls
    ledger.running = 20  # what is settled fills the limit by itself
    with pytest.raises(ai_quota.QuotaRefused):
        admit(caller="reader")


def test_a_limit_of_zero_refuses_without_a_grace_lookup(monkeypatch, frozen):  # S9
    ledger = Ledger(monkeypatch, limit=0, used=0)
    ledger.grace = True
    with pytest.raises(ai_quota.QuotaRefused) as refused:
        admit()
    assert refused.value.resets_at is None and refused.value.retry_after is None
    assert ledger.calls == ["lock", "policy"], "a limit of 0 reads no usage"
    assert ledger.inserted == []
    assert refused.value.detail.startswith("AI isn't included in your plan")


def test_a_refusal_reads_the_window_once(monkeypatch, frozen):  # U6c, audit 1
    """`used` and the reset come from one read: two reads let a settlement
    committed between them say "AI isn't included" to a capped reader."""
    ledger = Ledger(monkeypatch, limit=100, used=120)
    with pytest.raises(ai_quota.QuotaRefused) as refused:
        admit()
    assert ledger.calls == ["lock", "policy", "rows", "grace", "settled"]
    assert refused.value.retry_after is not None
    assert refused.value.detail.startswith("AI token limit reached")


def test_a_capped_refusal_never_says_ai_isnt_included():  # U6c, audit 1
    refusal = ai_quota.QuotaRefused(
        limit=100, window_seconds=WINDOW, resets_at=None, now=NOW
    )
    assert refusal.detail == "AI token limit reached: 100 tokens per 30 days."
    assert refusal.retry_after is None


def test_the_reset_is_said_to_the_second_rounded_up():  # U6c
    refusal = ai_quota.QuotaRefused(
        limit=100,
        window_seconds=WINDOW,
        resets_at=datetime(2027, 1, 14, 15, 54, 0, 104587),
        now=NOW,
    )
    assert refusal.detail.endswith("Resets at 2027-01-14T15:54:01Z.")


def test_uncapped_reads_no_usage(monkeypatch, frozen):  # U7
    ledger = Ledger(monkeypatch, limit=None, used=10**9)
    assert admit().admission is AiAdmission.UNCAPPED
    assert ledger.calls == ["lock", "policy", "insert", "commit"]


def test_grace_does_not_chain():  # S4
    """The grace lookup asks for an `under_limit` row only: a reader whose
    window holds only `grace` rows finds none, and is refused."""
    seen: list[str] = []

    class Recording:
        async def execute(self, statement: Any) -> Any:
            seen.append(str(statement.compile(compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(scalar_one=lambda: False)

    found = asyncio.run(
        ai_usage_repo.has_under_limit_admission_since_on_db(
            Recording(), READER, "observer", NOW
        )
    )
    assert found is False
    [sql] = seen
    assert "admission = 'under_limit'" in sql
    assert "caller = 'observer'" in sql, "grace must be the same caller's"
    assert "'grace'" not in sql
    assert (
        ai_quota.admission_decision(limit=100, used=150, under_limit_within_grace=found)
        is None
    )


def test_relimit_applies_to_the_next_admission_only(monkeypatch, frozen):  # S7
    ledger = Ledger(monkeypatch, limit=1000, used=0)
    first = admit(reserved_tokens=500)
    assert first.admission is AiAdmission.UNDER_LIMIT
    # The admin lowers the limit while the first call runs.
    ledger.policy.ai_token_limit = 100
    ledger.rows = [(NOW, 500)]  # the first call's reservation, in flight
    with pytest.raises(ai_quota.QuotaRefused):
        admit()
    # The call in flight still ends and settles as usual.
    asyncio.run(
        ai_quota.settle(
            first.usage_id,
            status=AiUsageStatus.ANSWERED,
            upstream_status=200,
            charge=Charge(400, 50, 450, False),
        )
    )
    [settled] = ledger.settled
    assert settled["usage_id"] == 42 and settled["charged_tokens"] == 450


# --- AC6: the stack's real failures at admission -------------------------------------------


def _policy_read_fails_as_the_stack_does(monkeypatch) -> FakeDb:
    """The lock passes; the real Policy read runs on a session whose statement
    fails, and `execute_db_statement` turns that into a 500."""
    monkeypatch.setattr(ai_quota, "lock_reader_for_admission_on_db", AsyncMock())
    db = FakeDb(
        fails_with=sqlalchemy.exc.OperationalError(
            "SELECT", {}, Exception("server closed the connection")
        )
    )
    monkeypatch.setattr(ai_quota, "db_session", fake_db_session(db))
    return db


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
def test_admit_maps_store_errors_to_unavailable(monkeypatch, frozen, failure):  # U7c
    insert = AsyncMock()
    monkeypatch.setattr(ai_quota, "insert_reservation_on_db", insert)
    if isinstance(failure, HTTPException):
        db = _policy_read_fails_as_the_stack_does(monkeypatch)
    else:
        db = FakeDb(fails_with=failure)
        monkeypatch.setattr(ai_quota, "db_session", fake_db_session(db))
    logger = MagicMock()
    monkeypatch.setattr(ai_quota, "logger", logger)
    with pytest.raises(ai_quota.AiUsageUnavailable):
        admit()
    insert.assert_not_called()
    assert db.commits == 0
    assert logger.error.called
    assert READER not in str(logger.mock_calls)


def test_a_4xx_http_exception_is_not_taken_for_an_outage(monkeypatch, frozen):
    Ledger(monkeypatch, limit=10)
    monkeypatch.setattr(
        ai_quota,
        "get_scheduling_for_pubkey_on_db",
        AsyncMock(side_effect=HTTPException(status_code=404)),
    )
    with pytest.raises(HTTPException):
        admit()


def test_no_policy_refuses_at_admission(monkeypatch, frozen):  # U7d (admit)
    ledger = Ledger(monkeypatch, limit=10)
    ledger.policy = None  # type: ignore[assignment]
    with pytest.raises(ai_quota.AiUsageUnavailable):
        admit()
    assert ledger.inserted == []


# --- AC9: settlement ----------------------------------------------------------------------


def test_settle_records_the_charge(monkeypatch, frozen):  # U9
    ledger = Ledger(monkeypatch, limit=10)
    asyncio.run(
        ai_quota.settle(
            7,
            status=AiUsageStatus.CUT_SHORT,
            upstream_status=200,
            charge=Charge(None, None, 33, True),
        )
    )
    assert ledger.settled == [
        {
            "usage_id": 7,
            "status": AiUsageStatus.CUT_SHORT,
            "upstream_status": 200,
            "prompt_tokens": None,
            "completion_tokens": None,
            "charged_tokens": 33,
            "estimated": True,
            "ended_at": NOW,
        }
    ]


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
def test_settle_never_raises(monkeypatch, failure):  # U9e
    if isinstance(failure, (ConnectionRefusedError, OSError)):
        db = FakeDb(fails_with=failure)
        monkeypatch.setattr(ai_quota, "db_session", fake_db_session(db))
    else:
        monkeypatch.setattr(ai_quota, "db_session", fake_db_session(FakeDb()))
        monkeypatch.setattr(
            ai_quota, "settle_usage_on_db", AsyncMock(side_effect=failure)
        )
    logger = MagicMock()
    monkeypatch.setattr(ai_quota, "logger", logger)
    asyncio.run(
        ai_quota.settle(
            9, status=AiUsageStatus.ANSWERED, upstream_status=200, charge=NOTHING
        )
    )
    assert "call 9 couldn't be settled" in str(logger.error.call_args)


# --- AC9: reading what a call cost ---------------------------------------------------------


def test_charge_is_the_reported_usage_when_there_is_one():
    assert charge_for(Usage(30, 12), 4000, 999) == Charge(30, 12, 42, False)


def test_charge_is_an_estimate_without_usage():
    assert charge_for(None, 401, 9) == Charge(None, None, 101 + 3, True)


def _feed(meter: StreamMeter, chunks: list[bytes]) -> StreamMeter:
    for chunk in chunks:
        meter.feed(chunk)
    meter.finish()
    return meter


def test_stream_reader_frames_split_across_chunks():  # U9d
    frames = (
        b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":40,"completion_tokens":9}}\n\n'
        b"data: [DONE]\n\n"
    )
    for size in (1, 3, 7, len(frames)):
        chunks = [frames[i : i + size] for i in range(0, len(frames), size)]
        meter = _feed(StreamMeter(), chunks)
        assert meter.usage == Usage(40, 9), size
        assert meter.text_chars == 5 and meter.done


def test_stream_reader_crlf_lines():  # U9d
    frames = (
        b'data: {"choices":[{"delta":{"content":"abc"}}]}\r\n\r\n'
        b'data: {"usage":{"prompt_tokens":1,"completion_tokens":2}}\r\n\r\n'
        b"data: [DONE]\r\n\r\n"
    )
    meter = _feed(StreamMeter(), [frames])
    assert meter.usage == Usage(1, 2) and meter.text_chars == 3 and meter.done


def test_stream_reader_counts_reasoning_fields():  # U9d
    frame = {
        "choices": [
            {"delta": {"reasoning_content": "abcd", "content": "ef"}},
            {"delta": {"reasoning": "ghi"}},
        ]
    }
    meter = _feed(StreamMeter(), [f"data: {json.dumps(frame)}\n\n".encode()])
    assert meter.text_chars == 9
    assert meter.usage is None and meter.done is False


def test_tool_calls_count_in_the_estimate():  # R11 (story 2)
    # A tool-call answer carries no `content`: its name and arguments are
    # what the model wrote (ADR ai-gateway/0002 D8).
    pieces = [
        {"tool_calls": [{"index": 0, "function": {"name": "search", "arguments": ""}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": '{"q":'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": '"x"}'}}]},
        {"tool_calls": "not a list"},
        {"tool_calls": [{"function": "not an object"}, 7]},
    ]
    frames = "".join(
        f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in pieces
    )
    meter = _feed(StreamMeter(), [frames.encode()])
    assert meter.text_chars == len("search") + len('{"q":') + len('"x"}')

    message = {
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "find", "arguments": "{}"},
            },
            {
                "id": "c2",
                "type": "function",
                "function": {"name": "go", "arguments": None},
            },
        ],
    }
    body = BodyMeter()
    body.feed(json.dumps({"choices": [{"message": message}]}).encode())
    body.finish()
    assert body.text_chars == len("find") + len("{}") + len("go")


def test_stream_reader_without_done_is_not_done():  # U9d
    meter = _feed(StreamMeter(), [b'data: {"choices":[]}\n\n'])
    assert meter.done is False


def test_stream_reader_ignores_lines_that_are_not_json_frames():  # U9d
    chunks = [
        b": keep-alive\n\n",
        b"event: ping\n",
        b"data: not json\n\n",
        b"data: [1, 2]\n\n",
        b'data: {"choices":"no"}\n\n',
        b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n',
        b"data: [DONE]",  # the last line, unterminated: read at finish
    ]
    meter = _feed(StreamMeter(), chunks)
    assert meter.text_chars == 2 and meter.done and meter.usage is None


@pytest.mark.parametrize(
    "usage",
    [
        "bad",
        [1, 2],
        {"prompt_tokens": -1, "completion_tokens": 3},
        {"prompt_tokens": 1.5, "completion_tokens": 3},
        {"prompt_tokens": True, "completion_tokens": 3},
        {"prompt_tokens": "4", "completion_tokens": 3},
        {"prompt_tokens": 4},
        None,
    ],
    ids=[
        "a string",
        "a list",
        "negative",
        "a float",
        "a bool",
        "a numeric string",
        "missing a field",
        "null",
    ],
)
def test_malformed_usage_is_treated_as_missing(usage):  # S8
    assert read_usage(usage) is None
    frame = json.dumps({"choices": [], "usage": usage})
    assert _feed(StreamMeter(), [f"data: {frame}\n\n".encode()]).usage is None
    body = BodyMeter()
    body.feed(json.dumps({"choices": [], "usage": usage}).encode())
    body.finish()
    assert body.usage is None


def test_a_later_malformed_usage_does_not_erase_a_good_one():  # S8
    good = b'data: {"usage":{"prompt_tokens":3,"completion_tokens":4}}\n\n'
    bad = b'data: {"usage":"bad"}\n\n'
    assert _feed(StreamMeter(), [good, bad]).usage == Usage(3, 4)


def test_a_stream_of_one_endless_line_is_read_in_linear_time():
    # 16 MB with no line end, in 16 KiB chunks: each byte is looked at once and
    # none past MAX_STREAM_LINE_BYTES is held, and the frames after it still count.
    meter = StreamMeter()
    chunk = b"x" * (16 * 1024)
    started = time.monotonic()
    for _ in range(1024):
        meter.feed(chunk)
    assert len(meter._pending) == 0
    meter.feed(b'\ndata: {"choices":[{"delta":{"content":"hi"}}]}\n\n')
    meter.feed(b'data: {"usage":{"prompt_tokens":3,"completion_tokens":4}}\n\n')
    meter.feed(b"data: [DONE]\n\n")
    meter.finish()
    assert time.monotonic() - started < 2
    assert meter.usage == Usage(3, 4) and meter.done
    assert meter.text_chars == 16 * 1024 * 1024 + 2


def test_a_line_at_the_bound_is_still_parsed():
    frame = b'data: {"usage":{"prompt_tokens":1,"completion_tokens":2}}'
    line = frame + b" " * (MAX_STREAM_LINE_BYTES - len(frame))
    meter = _feed(StreamMeter(), [line[:7], line[7:], b"\n"])
    assert meter.usage == Usage(1, 2) and meter.text_chars == 0
    over = _feed(StreamMeter(), [line + b" ", b"\n"])
    assert over.usage is None and over.text_chars == MAX_STREAM_LINE_BYTES + 1


def test_body_meter_reads_usage_and_message_text():
    meter = BodyMeter()
    body = {
        "choices": [{"message": {"content": "hello", "reasoning_content": "hm"}}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 2},
    }
    raw = json.dumps(body).encode()
    meter.feed(raw[:10])
    meter.feed(raw[10:])
    meter.finish()
    assert meter.usage == Usage(8, 2) and meter.text_chars == 7


def test_a_body_too_large_to_parse_counts_as_text():
    meter = BodyMeter()
    chunk = b"x" * (1024 * 1024)
    for _ in range(MAX_PARSED_BODY_BYTES // len(chunk) + 1):
        meter.feed(chunk)
    meter.finish()
    assert meter.usage is None
    assert meter.text_chars == MAX_PARSED_BODY_BYTES + len(chunk)


def _compiled(statement) -> str:
    from sqlalchemy.dialects import postgresql

    return str(
        statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def test_a_row_in_flight_counts_its_reservation():  # U6, m4 without PostgreSQL
    counted = _compiled(ai_usage_repo._COUNTED)
    assert (
        "WHEN (ai_usage.status = 'in_flight') THEN ai_usage.reserved_tokens" in counted
    )
    assert "ELSE coalesce(ai_usage.charged_tokens, 0)" in counted


def test_settle_only_touches_a_row_in_flight():  # U9, m2 without PostgreSQL
    db = MagicMock()
    db.execute = AsyncMock(return_value=SimpleNamespace(rowcount=0))
    settled = asyncio.run(
        ai_usage_repo.settle_usage_on_db(
            db,
            7,
            status=AiUsageStatus.ANSWERED,
            upstream_status=200,
            prompt_tokens=1,
            completion_tokens=2,
            charged_tokens=3,
            estimated=False,
            ended_at=datetime(2026, 12, 15),
        )
    )
    assert settled is False, "a row already settled is reported as not settled"
    [statement] = db.execute.await_args.args
    where = _compiled(statement).split(" WHERE ", 1)[1]
    assert "ai_usage.id = 7" in where
    assert "ai_usage.status = 'in_flight'" in where
