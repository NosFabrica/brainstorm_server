"""login_client against real Postgres: the upsert, the generated `client` and
NULLS NOT DISTINCT. Requires migrations at head; deselect with `-m 'not integration'`."""

import asyncio
import secrets

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db_models import BrainstormNsec, BrainstormRequest
from app.repos.brainstorm_nsec import (
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
)
from app.repos.brainstorm_request_repo import (
    build_recent_active_pubkeys_stmt,
    create_brainstorm_request_on_db,
)
from app.repos.login_client_repo import (
    list_login_clients_on_db,
    record_login_client_on_db,
    set_signup_client_on_db,
)

pytestmark = pytest.mark.integration


def run(main):
    async def _go():
        engine = create_async_engine(settings.db_url, poolclass=NullPool)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        pubkey = secrets.token_hex(32)
        try:
            async with factory() as db:
                await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
                await db.commit()
            return await main(factory, pubkey)
        finally:
            async with factory() as db:
                await db.execute(
                    delete(BrainstormRequest).where(BrainstormRequest.pubkey == pubkey)
                )
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == pubkey)
                )
                await db.commit()
            await engine.dispose()

    return asyncio.run(_go())


async def _login(factory, pubkey, client_tag, origin_host):
    async with factory() as db:
        await record_login_client_on_db(db, pubkey, client_tag, origin_host)
        await db.commit()


async def _clients(factory, pubkey):
    async with factory() as db:
        return [
            (r.client, r.client_tag, r.origin_host, r.login_count)
            for r in await list_login_clients_on_db(db, pubkey)
        ]


def test_a_repeat_login_from_one_client_counts_on_one_row():
    async def main(factory, pubkey):
        await _login(factory, pubkey, None, "nostria.app")
        await _login(factory, pubkey, "Nostria", None)
        await _login(factory, pubkey, "Nostria", "nostria.app")
        return await _clients(factory, pubkey)

    assert run(main) == [
        ("Nostria", "Nostria", "nostria.app", 2),
        ("nostria.app", None, "nostria.app", 1),
    ]


def test_unknown_logins_share_one_row():
    async def main(factory, pubkey):
        await _login(factory, pubkey, None, None)
        await _login(factory, pubkey, None, None)
        return await _clients(factory, pubkey)

    assert run(main) == [(None, None, None, 2)]


def test_the_user_list_carries_signup_and_last_client():
    async def main(factory, pubkey):
        async with factory() as db:
            await set_signup_client_on_db(db, pubkey, "nostria.app")
            await create_brainstorm_request_on_db(db, "graperank", pubkey, pubkey)
            await db.commit()
        await _login(factory, pubkey, None, "nostria.app")
        await _login(factory, pubkey, "Amethyst", None)
        async with factory() as db:
            rows = await db.execute(build_recent_active_pubkeys_stmt(search=pubkey))
            return [(r.signup_client, r.last_client) for r in rows]

    assert run(main) == [("nostria.app", "Amethyst")]
