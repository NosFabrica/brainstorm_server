"""The two lines a request logs, as plain ASGI middleware."""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import request_log
from app.core.request_log import LogRequests


@pytest.fixture
def lines(monkeypatch) -> list[str]:
    logged: list[str] = []
    monkeypatch.setattr(request_log.logger, "info", logged.append)
    return logged


def _client() -> TestClient:
    app = FastAPI()

    @app.get("/teapot", status_code=418)
    async def teapot():
        return {"ok": True}

    @app.get("/broken")
    async def broken():
        raise RuntimeError("no")

    app.add_middleware(LogRequests)
    return TestClient(app, raise_server_exceptions=False)


def test_the_two_lines_keep_their_format(lines):
    assert _client().get("/teapot?token=secret").json() == {"ok": True}
    start, end = lines
    rid = re.fullmatch(r"rid=([A-Z0-9]{6}) start request path=/teapot", start)[1]
    assert re.fullmatch(rf"rid={rid} completed_in=\d+\.\d\dms status_code=418", end)


def test_the_path_is_redacted(lines, monkeypatch):
    monkeypatch.setattr(request_log, "redact_path", lambda path: "/hidden")
    _client().get("/teapot")
    assert lines[0].endswith("path=/hidden")


def test_a_request_that_raises_logs_its_start_only(lines):
    assert _client().get("/broken").status_code == 500
    assert len(lines) == 1


def test_the_app_logs_through_it_and_lets_browsers_keep_a_preflight(lines):
    from app.api import app

    response = TestClient(app).options(
        "/health",
        headers={
            "Origin": "https://brainstorm.world",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.headers["access-control-max-age"] == "7200"
    assert len(lines) == 2
