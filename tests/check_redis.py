"""Diagnose Redis connectivity — fetches URL from .env, redacts the password.

Usage:
    python tests/check_redis.py

Reads REDIS_URL from the project-root .env, attempts to connect + PING,
and reports the exact failure mode (protocol mismatch vs auth failure vs
network unreachable). The password is masked in all output.
"""
import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_env() -> dict[str, str]:
    """Parse .env manually without printing any values."""
    if not ENV_PATH.exists():
        print(f"FAIL: .env not found at {ENV_PATH}")
        sys.exit(1)
    env: dict[str, str] = {}
    with open(ENV_PATH, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env


def redact(url: str) -> str:
    """Replace `redis://user:PASSWORD@host:port/db` with `redis://user:***@host:port/db`."""
    parsed = urlparse(url)
    if parsed.password is None:
        return url
    return f"{parsed.scheme}://{parsed.username}:***@{parsed.hostname}:{parsed.port}{parsed.path}"


async def probe(redis_url: str) -> None:
    import redis.asyncio as redis_async

    print(f"\nREDIS_URL = {redact(redis_url)}")
    parsed = urlparse(redis_url)
    print(f"  scheme  = {parsed.scheme}")
    print(f"  host    = {parsed.hostname}")
    print(f"  port    = {parsed.port}")
    print(f"  db      = {parsed.path}")

    # Detect protocol mismatch.
    if parsed.scheme == "redis":
        print(
            "\n  ⚠ WARNING: scheme is 'redis://' (plaintext). "
            "Upstash / Render Key Value Store / Redis Cloud REQUIRE "
            "'rediss://' (TLS). If your provider is one of these, "
            "change the URL."
        )
    elif parsed.scheme == "rediss":
        print("\n  ✓ scheme is 'rediss://' (TLS) — correct for cloud providers.")

    print("\n→ Connecting…")
    client = redis_async.from_url(
        redis_url,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    try:
        print("→ PING…")
        pong = await client.ping()
        print(f"✓ PING returned: {pong!r}")
        print("\n✅ Redis is reachable and responding")
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


def main() -> None:
    env = load_env()
    url = env.get("REDIS_URL")
    if not url:
        print("FAIL: REDIS_URL is not set in .env")
        sys.exit(1)
    try:
        asyncio.run(probe(url))
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(130)
    except Exception as e:
        print(f"\n❌ FAIL: {type(e).__name__}: {e}")
        print("\nTroubleshooting checklist:")
        print("  1. For Upstash / Render KV / Redis Cloud, URL must start with 'rediss://' (TLS)")
        print("  2. Verify the password between ':' and '@' is correct")
        print("  3. Verify the host is reachable from this machine (try: ping <host>)")
        print("  4. Check firewall / corporate VPN blocks outbound 6379 or 6380")
        sys.exit(2)


if __name__ == "__main__":
    main()