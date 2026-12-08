import pytest

from app.core import scorecard_database


@pytest.fixture(autouse=True)
def _scorecard_engine_per_test():
    # Tests run their bodies in loops of their own; an engine must not outlive one.
    scorecard_database._engine = None
    yield
    scorecard_database._engine = None
