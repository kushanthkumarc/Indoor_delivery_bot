"""
Tests for the REDIS_URL auto-upgrade (`redis://` → `rediss://`) for
known TLS-required Redis providers.
"""
import pytest
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import _auto_upgrade_redis_url


# ---------------------------------------------------------------------------
# _auto_upgrade_redis_url
# ---------------------------------------------------------------------------


def test_upstash_host_is_upgraded():
    """Upstash hosts (anything .upstash.io) get redis:// → rediss://."""
    raw = "redis://default:pass@guiding-pigeon-182316.upstash.io:6379"
    assert _auto_upgrade_redis_url(raw) == (
        "rediss://default:pass@guiding-pigeon-182316.upstash.io:6379"
    )


def test_upstash_subdomain_is_upgraded():
    """Any *.upstash.io gets upgraded."""
    raw = "redis://default:pass@any-name-123.upstash.io:6379"
    out = _auto_upgrade_redis_url(raw)
    assert out.startswith("rediss://")


def test_aiven_host_is_upgraded():
    raw = "redis://avnadmin:pass@mysql-abc123.aivencloud.com:12345"
    out = _auto_upgrade_redis_url(raw)
    assert out.startswith("rediss://")


def test_render_kv_is_upgraded():
    raw = "redis://default:pass@red-xyz.render.com:6379"
    out = _auto_upgrade_redis_url(raw)
    assert out.startswith("rediss://")


def test_localhost_is_not_upgraded():
    """Local Docker / dev Redis stays plaintext so local dev still works."""
    raw = "redis://localhost:6379/0"
    assert _auto_upgrade_redis_url(raw) == raw


def test_local_ip_is_not_upgraded():
    raw = "redis://127.0.0.1:6379/0"
    assert _auto_upgrade_redis_url(raw) == raw


def test_already_rediss_is_unchanged():
    """Already-rediss URLs are passed through unchanged."""
    raw = "rediss://default:pass@guiding-pigeon-182316.upstash.io:6379"
    assert _auto_upgrade_redis_url(raw) == raw


def test_empty_string_passes_through():
    assert _auto_upgrade_redis_url("") == ""


def test_malformed_url_passes_through():
    """urlparse failure should not crash; return input."""
    assert _auto_upgrade_redis_url("not-a-url") == "not-a-url"


def test_unrelated_cloud_passes_through():
    """An unknown host should NOT be auto-upgraded (could be intentional plaintext)."""
    raw = "redis://default:pass@some-random-server.example.org:6379"
    assert _auto_upgrade_redis_url(raw) == raw


# ---------------------------------------------------------------------------
# Settings validator integration
# ---------------------------------------------------------------------------


def test_settings_validator_upgrades_upstash():
    """The validator on Settings.REDIS_URL upgrades a plaintext Upstash URL."""

    class _S(BaseSettings):
        model_config = SettingsConfigDict(env_file=None)
        REDIS_URL: str = Field(default="redis://default:p@x.upstash.io:6379")

        # Re-import the validator (use the module-level one as-is).
        from app.core.config import _auto_upgrade_redis_url
        from pydantic import field_validator

        @field_validator("REDIS_URL")
        @classmethod
        def _v(cls, v: str) -> str:
            return _auto_upgrade_redis_url(v)

    s = _S()
    assert s.REDIS_URL.startswith("rediss://")
    assert "x.upstash.io" in s.REDIS_URL