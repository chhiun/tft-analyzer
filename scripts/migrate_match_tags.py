"""Add platform, patch, and elo_bucket columns to matches and backfill existing rows.

Usage:
    uv run python scripts/migrate_match_tags.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.db.repository import get_latest_ddragon_patch  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402


async def main() -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "ALTER TABLE matches "
                "ADD COLUMN IF NOT EXISTS platform VARCHAR(16) NOT NULL DEFAULT 'unknown';"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE matches "
                "ADD COLUMN IF NOT EXISTS patch VARCHAR(32) NOT NULL DEFAULT 'unknown';"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE matches "
                "ADD COLUMN IF NOT EXISTS elo_bucket VARCHAR(32) NOT NULL DEFAULT 'unknown';"
            )
        )
        await conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_matches_platform ON matches (platform);")
        )
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_matches_patch ON matches (patch);"))
        await conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_matches_elo_bucket ON matches (elo_bucket);")
        )

    async with AsyncSessionLocal() as session:
        active_patch = await get_latest_ddragon_patch(session)
        print(f"Active Data Dragon patch detected: {active_patch}")

        # 1. Backfill platform from match_id prefix (e.g. TW2_471747628 -> tw2)
        await session.execute(
            text(
                "UPDATE matches "
                "SET platform = LOWER(SPLIT_PART(match_id, '_', 1)) "
                "WHERE platform = 'unknown' AND position('_' in match_id) > 0;"
            )
        )

        # 2. Backfill patch from game_version regex or active Data Dragon patch
        await session.execute(
            text(
                "UPDATE matches "
                "SET patch = COALESCE("
                "  (regexp_match(game_version, '(\\d+\\.\\d+)'))[1], "
                "  :fallback_patch"
                ") "
                "WHERE patch = 'unknown';"
            ),
            {"fallback_patch": active_patch},
        )

        # 3. Backfill elo_bucket by checking highest tracked_player tier present in each match
        await session.execute(
            text(
                """
                UPDATE matches m
                SET elo_bucket = sub.bucket
                FROM (
                    SELECT
                        p.match_id,
                        CASE
                            WHEN BOOL_OR(tp.source IN ('challenger', 'grandmaster', 'master'))
                                THEN 'master_plus'
                            WHEN BOOL_OR(tp.source LIKE 'diamond%')
                                THEN 'diamond'
                            WHEN BOOL_OR(tp.source LIKE 'emerald%')
                                THEN 'emerald'
                            ELSE 'personal'
                        END AS bucket
                    FROM participants p
                    LEFT JOIN tracked_players tp ON tp.puuid = p.puuid
                    GROUP BY p.match_id
                ) sub
                WHERE m.match_id = sub.match_id
                  AND m.elo_bucket = 'unknown';
                """
            )
        )
        await session.commit()

        # Print breakdown summary
        res = await session.execute(
            text(
                """
                SELECT patch, platform, elo_bucket, COUNT(*) AS match_count
                FROM matches
                GROUP BY patch, platform, elo_bucket
                ORDER BY patch DESC, platform, elo_bucket;
                """
            )
        )
        print("\n=== Backfilled Match Classification Breakdown ===")
        for patch, platform, bucket, cnt in res.all():
            print(f"  patch={patch:<6} | platform={platform:<4} | elo={bucket:<12} | matches={cnt}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
