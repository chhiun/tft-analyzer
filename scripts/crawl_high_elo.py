"""CLI tool to crawl high-elo (Challenger / GM / Master) TFT matches into PostgreSQL.

Usage:
    uv run python scripts/crawl_high_elo.py --platforms tw2 na1 --players 300 --matches-per-player 3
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
from app.db.repository import get_warehouse_stats  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.services.crawler import crawl_high_elo_matches, expand_tier_targets  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Crawl high-elo TFT matches into PostgreSQL.")
    parser.add_argument(
        "--platforms",
        nargs="+",
        default=["tw2"],
        help="One or more platform codes (e.g. tw2 na1 kr)",
    )
    parser.add_argument(
        "--tiers",
        nargs="+",
        default=["challenger", "grandmaster", "master"],
        help="Ladder tiers to crawl (e.g. challenger grandmaster master diamond diamond_i)",
    )
    parser.add_argument("--players", type=int, default=200, help="Max ladder players per platform")
    parser.add_argument(
        "--matches-per-player", type=int, default=3, help="Recent matches to check per player"
    )
    parser.add_argument(
        "--max-new-matches",
        type=int,
        default=None,
        help="Optional cap on new matches fetched per platform",
    )
    parser.add_argument(
        "--skip-recent-hours",
        type=float,
        default=0.0,
        help="Skip players already crawled within the past N hours",
    )
    parser.add_argument(
        "--per-tier-wave",
        action="store_true",
        help="Crawl each expanded tier/division as its own checkpointed wave",
    )
    args = parser.parse_args()

    settings = get_settings()
    await init_db()

    def log_progress(msg: str) -> None:
        print(msg, flush=True)

    try:
        t0 = time.perf_counter()
        async with (
            RiotTFTClient(api_key=settings.riot_api_key) as client,
            AsyncSessionLocal() as session,
        ):
            tier_waves: list[list[str]]
            if args.per_tier_wave:
                tier_waves = [
                    [f"{t}_{d.lower()}" if d else t] for t, d in expand_tier_targets(args.tiers)
                ]
            else:
                tier_waves = [args.tiers]

            for platform in args.platforms:
                for wave_tiers in tier_waves:
                    result = await crawl_high_elo_matches(
                        session=session,
                        client=client,
                        platform=platform,
                        tiers=wave_tiers,
                        max_players=args.players,
                        matches_per_player=args.matches_per_player,
                        max_new_matches=args.max_new_matches,
                        skip_recently_crawled_hours=args.skip_recent_hours,
                        include_custom_tracked=(wave_tiers == tier_waves[0]),
                        on_progress=log_progress,
                    )
                    print(
                        f"\n=== [{result.platform.upper()} {'/'.join(wave_tiers)}] "
                        f"Crawl Summary ===\n"
                        f"Players scanned          : {result.players_scanned}\n"
                        f"Unique match IDs         : {result.unique_match_ids}\n"
                        f"Newly synced matches     : {result.newly_synced_matches}\n"
                        f"Skipped existing matches : {result.skipped_existing_matches}\n"
                        f"Newly added boards (8x)  : {result.newly_added_participants}\n",
                        flush=True,
                    )

            stats = await get_warehouse_stats(session)

        elapsed_s = time.perf_counter() - t0
        print(
            f"=== Warehouse Totals (elapsed {elapsed_s:.1f}s) ===\n"
            f"Total matches            : {stats['total_matches']}\n"
            f"Ranked matches (q=1100)  : {stats['ranked_matches']}\n"
            f"Total player boards      : {stats['total_participants']}\n"
            f"Active tracked players   : {stats['tracked_players']}",
            flush=True,
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
