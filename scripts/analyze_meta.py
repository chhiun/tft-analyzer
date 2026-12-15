"""Preview the generated TFT Meta Tier List and Artifact/Emblem Delta recommendations.

Usage:
    uv run python scripts/analyze_meta.py
    uv run python scripts/analyze_meta.py --patch 16.24 --min-elo diamond_plus
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.routes import ELO_FILTER_BUCKETS  # noqa: E402
from app.db.repository import get_ranked_meta_boards, get_static_asset_lookup  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.services.meta_analyzer import analyze_meta_comps, analyze_special_items  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze TFT Meta Tier List and special items.")
    parser.add_argument("--patch", default=None, help="Filter by patch (e.g. 16.24)")
    parser.add_argument("--platform", default=None, help="Filter by platform (e.g. tw2, na1)")
    parser.add_argument(
        "--min-elo",
        default="emerald_plus",
        choices=list(ELO_FILTER_BUCKETS.keys()),
        help="Minimum elo filter (default: emerald_plus)",
    )
    parser.add_argument("--min-cluster", type=int, default=20, help="Min games per comp cluster")
    args = parser.parse_args()

    try:
        t_db0 = time.perf_counter()
        async with AsyncSessionLocal() as session:
            resolved_set, boards = await get_ranked_meta_boards(
                session,
                patch=args.patch,
                platform=args.platform,
                elo_buckets=ELO_FILTER_BUCKETS[args.min_elo],
                limit=50000,
            )
            lookup = await get_static_asset_lookup(session, locale="zh_TW")
        db_ms = (time.perf_counter() - t_db0) * 1000

        t_c0 = time.perf_counter()
        precomputed = analyze_meta_comps(
            boards,
            asset_lookup=lookup,
            tft_set_number=resolved_set,
            min_cluster_size=args.min_cluster,
        )
        cluster_ms = (time.perf_counter() - t_c0) * 1000
        tier_list, _, _ = precomputed

        t_s0 = time.perf_counter()
        specials = analyze_special_items(
            boards,
            asset_lookup=lookup,
            tft_set_number=resolved_set,
            min_item_games=10,
            min_pair_games=5,
            precomputed=precomputed,
        )
        special_ms = (time.perf_counter() - t_s0) * 1000

        print(
            f"=== Set {tier_list.tft_set_number} Meta Tier List "
            f"(boards={tier_list.boards_analyzed}, filter={args.min_elo}) ==="
        )
        print(
            f"Timings: DB load={db_ms:.1f}ms | Clustering={cluster_ms:.1f}ms | "
            f"Special items={special_ms:.1f}ms | Compute total={cluster_ms + special_ms:.1f}ms\n"
        )
        for comp in tier_list.comps[:12]:
            carry = max(
                comp.core_units,
                key=lambda u: sum(i.count for i in u.recommended_items),
                default=None,
            )
            items_str = (
                "/".join(i.name for i in carry.recommended_items[:3])
                if carry and carry.recommended_items
                else "-"
            )
            print(
                f"[{comp.tier}] {comp.name:<15} {comp.archetype_label:<8} "
                f"| score={comp.meta_score:5.1f} | avg={comp.avg_placement:.2f} "
                f"(top4={comp.top4_rate * 100:4.1f}%, win={comp.win_rate * 100:4.1f}%, "
                f"pick={comp.play_rate * 100:4.1f}%, n={comp.games:4d}) | 主裝: {items_str}"
            )

        print("\n=== Top Artifacts & Emblems (min_games=10, with Placement Delta) ===")
        for item in specials.items[:12]:
            holders_str = ", ".join(
                f"{h.unit_name}(Δ{h.delta:+.2f}, n={h.games})" for h in item.best_holders[:3]
            )
            comps_str = ", ".join(
                f"{c.comp_name}(Δ{c.delta:+.2f}, n={c.games})" for c in item.best_comps[:2]
            )
            tag = "神器" if item.category == "artifact" else "轉職"
            print(
                f"[{tag}] {item.item_name:<12} | avg={item.avg_placement:.2f} "
                f"(top4={item.top4_rate * 100:4.1f}%, n={item.games:3d}) "
                f"| 推薦攜帶: {holders_str or '-'} | 推薦陣容: {comps_str or '-'}"
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
