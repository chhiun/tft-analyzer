"""Initialize PostgreSQL tables and verify Redis connectivity.

Usage:
    uv run python scripts/init_db.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from redis.asyncio import Redis  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.session import engine  # noqa: E402


async def main() -> None:
    settings = get_settings()

    print("1. Creating PostgreSQL tables (if not exist)...")
    await init_db()

    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' ORDER BY tablename;"
            )
        )
        tables = [row[0] for row in result.fetchall()]
    print(f"   PostgreSQL connected! Tables in public schema: {tables}")
    await engine.dispose()

    print("2. Checking Redis connectivity...")
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        pong = await redis.ping()
        print(f"   Redis connected! PING -> {pong}")
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
