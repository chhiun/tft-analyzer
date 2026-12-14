"""Sync latest TFT static dictionary (champions, traits, items) from Riot Data Dragon.

Usage:
    uv run python scripts/sync_static_data.py --locale zh_TW
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clients.ddragon import DataDragonClient  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.services.static_data import sync_static_assets  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Sync TFT static dictionary into PostgreSQL.")
    parser.add_argument("--locale", default="zh_TW", help="Data Dragon locale (default: zh_TW)")
    args = parser.parse_args()

    await init_db()

    try:
        t0 = time.perf_counter()
        async with DataDragonClient() as client, AsyncSessionLocal() as session:
            result = await sync_static_assets(session=session, client=client, locale=args.locale)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        print("=== Static Dictionary Sync Result ===")
        print(f"Data Dragon version : {result.ddragon_version}")
        print(f"Locale              : {result.locale}")
        print(f"Champions synced    : {result.champions}")
        print(f"Traits synced       : {result.traits}")
        print(f"Items synced        : {result.items}")
        print(f"Total entries       : {result.total}")
        print(f"Elapsed             : {elapsed_ms:.1f} ms")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
