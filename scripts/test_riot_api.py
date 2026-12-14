"""Quick CLI script to verify RIOT_API_KEY and fetch recent TFT matches.

Usage:
    uv run python scripts/test_riot_api.py "YourGameName" "YourTag" --platform tw2 --count 5
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clients.riot import RiotTFTClient  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.services.summary import build_player_summary  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch recent TFT match summary for a Riot ID.")
    parser.add_argument("game_name", help="Riot ID game name (before #)")
    parser.add_argument("tag_line", help="Riot ID tag line (after #)")
    parser.add_argument("--platform", default=None, help="Platform code (default from .env: tw2)")
    parser.add_argument("--count", type=int, default=5, help="Number of recent matches (1-20)")
    args = parser.parse_args()

    settings = get_settings()
    platform = args.platform or settings.default_platform

    async with RiotTFTClient(api_key=settings.riot_api_key) as client:
        account = await client.get_account_by_riot_id(
            args.game_name, args.tag_line, platform=platform
        )
        puuid = account["puuid"]
        print(f"Found account: {account['gameName']}#{account['tagLine']} (puuid={puuid[:12]}...)")

        match_ids = await client.get_match_ids_by_puuid(puuid, count=args.count, platform=platform)
        print(f"Fetched {len(match_ids)} match IDs: {match_ids}")

        matches = [await client.get_match(mid, platform=platform) for mid in match_ids]
        summary = build_player_summary(puuid, matches)
        print("\n=== Personal TFT Summary ===")
        print(f"Games analyzed : {summary.games_analyzed}")
        print(f"Avg placement  : {summary.avg_placement}")
        print(f"Top 4 rate     : {summary.top4_rate * 100:.1f}%")
        print(f"Win rate       : {summary.win_rate * 100:.1f}%")
        print(f"Avg gold left  : {summary.avg_gold_left}")
        print(f"Avg level      : {summary.avg_level}")
        print("Top units      :", [(u.name, u.count) for u in summary.top_units])
        print("Top traits     :", [(t.name, t.count) for t in summary.top_active_traits])


if __name__ == "__main__":
    asyncio.run(main())
