import json
from asyncio import current_task
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Optional

from fastapi import HTTPException, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession
from sqlalchemy.ext.asyncio import (
    async_scoped_session,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.loggr import loggr


# SA's json_serializer must return a string. jsonable_encoder coerces exotic
# types (datetime, UUID, Pydantic) to JSON-safe Python objects; json.dumps
# turns them into the string SA expects.
def _json_serializer(value: Any) -> str:
    return json.dumps(jsonable_encoder(value))


engine = create_async_engine(
    settings.db_url,
    future=True,
    echo=False,
    json_serializer=_json_serializer,
    pool_size=20,
    max_overflow=80,
    # A request that finds every connection taken fails soon, instead of joining
    # a queue that outlives its caller.
    pool_timeout=10,
    pool_pre_ping=True,
    connect_args={"command_timeout": 180.0},
)

async_session_factory = async_sessionmaker(
    bind=engine, expire_on_commit=False, future=True
)
AsyncScopedSession = async_scoped_session(async_session_factory, scopefunc=current_task)


logger = loggr.get_logger(__name__)


@asynccontextmanager
async def db_session() -> AsyncGenerator:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except SQLAlchemyError as sql_ex:
            await session.rollback()
            raise sql_ex
        except HTTPException as http_ex:
            await session.rollback()
            raise http_ex
        finally:
            await session.close()


async def get_db() -> AsyncGenerator:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except SQLAlchemyError as sql_ex:
            await session.rollback()
            raise sql_ex
        except HTTPException as http_ex:
            await session.rollback()
            raise http_ex
        finally:
            await session.close()


async def release_connection(db: AsyncDBSession) -> None:
    """End the session's transaction, which gives its connection back to the
    pool; the session can be used again. For a handler that has read what it
    needs here and now waits on something slower: `get_db`'s session is
    otherwise held until the response is sent."""
    await db.commit()


async def execute_db_statement(db: AsyncDBSession, statement, current_function: str):
    try:
        existing_data = await db.execute(statement)
        return existing_data

    except SQLAlchemyError as ex:
        # The error's kinds, not its text: SQLAlchemy's carries the statement's
        # parameters (pubkeys, a ledger row), and the driver's message can quote a
        # key's value. `ex` itself once went as a stray argument with no slot in
        # the message, which printed a "Logging error" traceback in its place.
        orig = getattr(ex, "orig", None)  # a DBAPIError's driver error
        cause = type(orig).__name__ if orig is not None else None
        logger.error(
            f"SQLAlchemyError at {current_function} method: {type(ex).__name__}"
            + (f" ({cause})" if cause else "")
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=repr(ex)
        )


def handle_no_data(results: Any, message: Optional[str] = None) -> None:
    if not results:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=message)
