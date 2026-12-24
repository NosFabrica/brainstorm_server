"""The brainstorm_request index migrations can be run again after a build that was
cut off, which leaves the index behind INVALID and unused."""

import importlib.util
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.db_models import BrainstormRequest

FILES = (
    "d9b3f1a6c8e4_index_brainstorm_request_reads.py",
    "e2c7a4d9f1b6_index_brainstorm_request_scheduler.py",
)
VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _load(file: str):
    spec = importlib.util.spec_from_file_location("index_migration", VERSIONS / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=FILES)
def migration(request):
    return _load(request.param)


def _upgrade(migration, valid: bool | None) -> list[str]:
    migration.op = op = MagicMock()
    op.get_context.return_value.autocommit_block.return_value = nullcontext()
    op.get_bind.return_value.execute.return_value.scalar.return_value = valid
    migration.upgrade()
    return [call.args[0].split(" ix_")[0] for call in op.execute.call_args_list]


def test_a_fresh_database_gets_both_indexes(migration):
    assert _upgrade(migration, None) == ["CREATE INDEX CONCURRENTLY"] * 2


def test_an_invalid_leftover_is_dropped_and_built_again(migration):
    assert (
        _upgrade(migration, False)
        == ["DROP INDEX CONCURRENTLY IF EXISTS", "CREATE INDEX CONCURRENTLY"] * 2
    )


def test_a_finished_index_is_left_alone(migration):
    assert _upgrade(migration, True) == []


def test_the_model_declares_the_same_indexes():
    declared = {index.name for index in BrainstormRequest.__table__.indexes}
    assert declared == {name for file in FILES for name in _load(file).INDEXES}
