"""`execute_db_statement` turns a statement's SQLAlchemyError into a 500 and logs
the error's kinds only. No database."""

import asyncio
from unittest.mock import MagicMock

import pytest
import sqlalchemy.exc
from fastapi import HTTPException

from app.core import database
from tests.ai_gateway_support import FakeDb

SECRET = "ab" * 32


def _failing() -> sqlalchemy.exc.SQLAlchemyError:
    return sqlalchemy.exc.IntegrityError(
        "INSERT INTO ai_usage (pubkey) VALUES ($1)",
        {"pubkey": SECRET},
        Exception(f"duplicate key: Key (pubkey)=({SECRET}) already exists"),
    )


def test_a_failed_statement_logs_its_kinds_and_not_its_parameters(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(database, "logger", logger)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(
            database.execute_db_statement(FakeDb(fails_with=_failing()), "x", "f")
        )
    assert raised.value.status_code == 500
    (args, kwargs) = logger.error.call_args
    # One message, nothing beside it for the logger to fail to format.
    assert args == ("SQLAlchemyError at f method: IntegrityError (Exception)",)
    assert kwargs == {}
    assert SECRET not in str(logger.error.call_args_list)


def test_the_real_logger_formats_the_line(caplog):
    # Unstubbed: pytest's log capture raised on the stray argument the line once had.
    with pytest.raises(HTTPException):
        asyncio.run(
            database.execute_db_statement(FakeDb(fails_with=_failing()), "x", "f")
        )
    assert SECRET not in caplog.text
