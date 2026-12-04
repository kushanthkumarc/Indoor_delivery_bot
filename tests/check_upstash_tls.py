"""Verify Upstash Redis works with rediss:// (TLS) protocol.

Reads REDIS_URL from .env, swaps the redis:// prefix for rediss://, and
verifies the connection. The original .env is NOT modified.
"""
import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse


def load_redis_url() -> str:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        print(f"FAIL: .env not found at {env_path}")
        sys.exit(1)
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() == "REDIS_URL":
            return v.strip()
    print("FAIL: REDIS_URL not in .env")
    sys.exit(1)


def redact(url: str) -> str:
    p = urlparse(url)
    if p.password is None:
        return url
    return f"{p.scheme}://{p.username}:***@{p.hostname}:{p.port}{p.path}"


async def probe(url: str) -> None:
    import redis.asyncio as redis_async

    print(f"\nProbing with URL = {redact(url)}")
    parsed = urlparse(url)
    print(f"  scheme = {parsed.scheme}")
    print(f"  host   = {parsed.hostname}")
    print(f"  port   = {parsed.port}")

    print("\n→ Connecting (with 5 s timeout)…")
    client = redis_async.from_url(
        url,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    try:
        print("→ PING…")
        pong = await client.ping()
        print(f"✓ PING returned: {pong!r}")

        print("→ SET test_key = 'hello-upstash'…")
        ok = await client.set("test:openai:probe", "hello-upstash", ex=60)
        print(f"✓ SET returned: {ok!r}")

        print("→ GET test_key…")
        val = await client.get("test:openai:probe")
        print(f"✓ GET returned: {val!r}")

        print("→ DEL test_key…")
        deleted = await client.delete("test:openai:probe")
        print(f"✓ DEL removed {deleted} key(s)")

        print("\n✅ Upstash Redis is fully reachable and responding")
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


async def main() -> None:
    original = load_redis_url()
    parsed = urlparse(original)

    # Build the rediss:// variant (without modifying .env).
    if parsed.scheme == "redis":
        tls_url = original.replace("redis://", "rediss://", 1)
        print("Detected plaintext URL in .env — testing with rediss:// (TLS) instead.")
    elif parsed.scheme == "rediss":
        tls_url = original
        print("Detected TLS URL in .env — testing as-is.")
    else:
        print(f"FAIL: unexpected scheme {parsed.scheme!r} in REDIS_URL")
        sys.exit(1)

    print(f"\nOriginal URL = {redact(original)}")
    print(f"Testing URL  = {redact(tls_url)}")

    try:
        await probe(tls_url)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        print(f"\n❌ FAIL: {type(e).__name__}: {e}")
        sys.exit(2)


if __name__ == "__main__":
    asyncio.run(main())