"""CLI tool to test incremental sync into PostgreSQL and DB-backed summary queries.

Usage:
    uv run python scripts/sync_player.py "Everlasting" "1013" --platform tw2 --count 20
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clients.riot import RiotTFTClient  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.repository import get_recent_player_matches, get_static_asset_lookup  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.services.summary import build_player_summary_from_participants  # noqa: E402
from app.services.sync import sync_player_matches  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Incrementally sync TFT matches into PostgreSQL.")
    parser.add_argument("game_name", help="Riot ID game name (before #)")
    parser.add_argument("tag_line", help="Riot ID tag line (after #)")
    parser.add_argument("--platform", default=None, help="Platform code (default from .env: tw2)")
    parser.add_argument("--count", type=int, default=20, help="Number of recent matches to check")
    args = parser.parse_args()

    settings = get_settings()
    platform = args.platform or settings.default_platform

    await init_db()

    try:
        async with (
            RiotTFTClient(api_key=settings.riot_api_key) as client,
            AsyncSessionLocal() as session,
        ):
            t0 = time.perf_counter()
            result = await sync_player_matches(
                session=session,
                client=client,
                game_name=args.game_name,
                tag_line=args.tag_line,
                platform=platform,
                count=args.count,
            )
            sync_ms = (time.perf_counter() - t0) * 1000

            print("=== Incremental Sync Result ===")
            print(f"Player           : {result.game_name}#{result.tag_line} ({result.platform})")
            print(f"Fetched IDs      : {result.total_fetched_ids}")
            print(f"Newly synced     : {result.newly_synced}")
            print(f"Skipped existing : {result.skipped_existing}")
            print(f"Sync elapsed     : {sync_ms:.1f} ms")

            t1 = time.perf_counter()
            rows = await get_recent_player_matches(session, result.puuid, limit=args.count)
            asset_lookup = await get_static_asset_lookup(session, locale="zh_TW")
            summary = build_player_summary_from_participants(
                [p for p, _ in rows], asset_lookup=asset_lookup
            )
            query_ms = (time.perf_counter() - t1) * 1000

            print("\n=== Summary from PostgreSQL ===")
            print(f"DB query elapsed : {query_ms:.1f} ms")
            print(f"Games analyzed   : {summary.games_analyzed}")
            print(f"Avg placement    : {summary.avg_placement}")
            print(f"Top 4 rate       : {summary.top4_rate * 100:.1f}%")
            print(f"Win rate         : {summary.win_rate * 100:.1f}%")
            print(f"Avg gold left    : {summary.avg_gold_left}")
            print(f"Avg level        : {summary.avg_level}")
            print(
                "Top units        :",
                [(f"{u.name} ({u.id})", u.count) for u in summary.top_units],
            )
            print(
                "Top traits       :",
                [(f"{t.name} ({t.id})", t.count) for t in summary.top_active_traits],
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
