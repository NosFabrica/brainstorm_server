import asyncio

import pytest
from neo4j import AsyncGraphDatabase

from app.core import scorecard_database
from app.core.config import settings
from app.repos import graph_members
from app.services import house_answers


@pytest.fixture(autouse=True)
def _scorecard_engine_per_test():
    # Tests run their bodies in loops of their own; an engine must not outlive one.
    scorecard_database._engine = None
    yield
    scorecard_database._engine = None


class _DriverPerLoop:
    """`driver.session()` on a driver of the running loop's own."""

    def __init__(self):
        self._drivers = {}

    def session(self):
        loop = asyncio.get_running_loop()
        if loop not in self._drivers:
            self._drivers[loop] = AsyncGraphDatabase.driver(
                settings.neo4j_db_url,
                auth=(settings.neo4j_db_username, settings.neo4j_db_password),
            )
        return self._drivers[loop].session()


@pytest.fixture(autouse=True)
def _graph_reads_per_test(monkeypatch):
    # The held reads open sessions of their own: a driver, like the engine, must
    # not outlive the loop it is used in, nor one test's graph be served to the
    # next.
    graph_members.clear()
    house_answers.clear()
    monkeypatch.setattr(graph_members, "neo4j_driver", _DriverPerLoop())
    yield
    graph_members.clear()
    house_answers.clear()
