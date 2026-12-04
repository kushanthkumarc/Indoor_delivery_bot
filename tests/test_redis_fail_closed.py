"""
Tests for Redis fail-closed behavior on /auth/login and /auth/register.

When Redis is unreachable (network error, protocol mismatch, AUTH failure),
the auth endpoints must NOT return a generic 500. They must return 503 and
a clear error code so the caller can distinguish this from other failures.

These tests use ASGI in-process transport so the monkeypatch actually
takes effect (the running uvicorn process can't be patched from pytest).
"""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest_asyncio.fixture
async def http():
    """In-process ASGI client — monkeypatches applied here actually affect the app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_login_returns_503_when_redis_unreachable(http, monkeypatch):
    """When check_rate_limit raises ConnectionError, /auth/login returns 503."""
    from app.auth import router as auth_router

    async def boom(*args, **kwargs):
        raise ConnectionError("simulated Redis down")

    monkeypatch.setattr(auth_router, "check_rate_limit", boom)

    r = await http.post(
        "/auth/login",
        json={"email": "anyone@example.com", "password": "any"},
    )
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "RATE_LIMITER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_register_returns_503_when_redis_unreachable(http, monkeypatch):
    """When check_rate_limit raises ConnectionError, /auth/register returns 503."""
    from app.auth import router as auth_router

    async def boom(*args, **kwargs):
        raise ConnectionError("simulated Redis down")

    monkeypatch.setattr(auth_router, "check_rate_limit", boom)

    r = await http.post(
        "/auth/register",
        json={
            "email": "fail-closed-test@example.com",
            "password": "FailClosed!2345",
            "name": "Fail Closed Test",
        },
    )
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "RATE_LIMITER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_login_returns_503_when_redis_auth_fails(http, monkeypatch):
    """When check_rate_limit raises AuthenticationError, /auth/login returns 503."""
    import redis.asyncio as redis_async

    from app.auth import router as auth_router

    async def boom(*args, **kwargs):
        raise redis_async.exceptions.AuthenticationError("bad creds")

    monkeypatch.setattr(auth_router, "check_rate_limit", boom)

    r = await http.post(
        "/auth/login",
        json={"email": "anyone@example.com", "password": "any"},
    )
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "RATE_LIMITER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_redis_client_has_resilience_kwargs():
    """Verify get_redis adds the resilience kwargs (keepalive, health check, retry)."""
    import inspect

    import app.db.redis as redis_mod

    src = inspect.getsource(redis_mod.get_redis)
    assert "socket_keepalive=True" in src
    assert "health_check_interval=30" in src
    assert "retry_on_timeout=True" in src
    assert "retry_on_error=" in src
    assert "ConnectionError" in src
    assert "TimeoutError" in src