import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.riot import RiotNotFoundError, RiotTFTClient
from app.db.repository import (
    get_existing_match_ids,
    get_latest_ddragon_patch,
    list_tracked_players,
    mark_tracked_players_crawled,
    save_match_payload,
    upsert_tracked_players,
)


class TrackedPlayerOut(BaseModel):
    puuid: str
    platform: str
    label: str
    source: str
    league_points: int | None = None
    is_active: bool = True


class CrawlResult(BaseModel):
    platform: str
    tiers_scanned: list[str]
    players_scanned: int
    raw_match_id_refs: int
    unique_match_ids: int
    newly_synced_matches: int
    skipped_existing_matches: int
    newly_added_participants: int


APEX_TIERS = ("challenger", "grandmaster", "master")
DIVISION_ORDER = ("I", "II", "III", "IV")


def expand_tier_targets(tiers: Sequence[str]) -> list[tuple[str, str | None]]:
    """Expand tier specs into (tier, division) pairs.

    Examples:
        'challenger' -> [('challenger', None)]
        'diamond'    -> [('diamond', 'I'), ('diamond', 'II'), ('diamond', 'III'), ('diamond', 'IV')]
        'diamond_i'  -> [('diamond', 'I')]
    """
    expanded: list[tuple[str, str | None]] = []
    for raw in tiers:
        token = raw.lower().strip()
        if token in APEX_TIERS:
            expanded.append((token, None))
        elif "_" in token:
            base_tier, div = token.split("_", 1)
            expanded.append((base_tier, div.upper()))
        else:
            for div in DIVISION_ORDER:
                expanded.append((token, div))
    return expanded


def infer_elo_bucket(tiers: Sequence[str]) -> str:
    """Infer match elo_bucket tag from the crawled ladder tiers."""
    lowered = [t.lower().strip() for t in tiers]
    if any(t in APEX_TIERS for t in lowered):
        return "master_plus"
    if any(t.startswith("diamond") for t in lowered):
        return "diamond"
    if any(t.startswith("emerald") for t in lowered):
        return "emerald"
    return "other"


def deduplicate_match_ids(per_player_ids: Sequence[Sequence[str]]) -> list[str]:
    """Flatten and deduplicate match IDs across multiple players while preserving order.

    High-elo players frequently land in the same lobbies, so deduplicating before
    querying PostgreSQL or Riot API eliminates redundant work.
    """
    seen: set[str] = set()
    unique: list[str] = []
    for ids in per_player_ids:
        for mid in ids:
            if mid not in seen:
                seen.add(mid)
                unique.append(mid)
    return unique


async def add_custom_tracked_player(
    session: AsyncSession,
    client: RiotTFTClient,
    game_name: str,
    tag_line: str,
    platform: str = "tw2",
    label: str | None = None,
) -> TrackedPlayerOut:
    """Resolve a pro/streamer Riot ID and add them to tracked_players."""
    account = await client.get_account_by_riot_id(game_name, tag_line, platform=platform)
    puuid = account["puuid"]
    canonical_name = account.get("gameName", game_name)
    canonical_tag = account.get("tagLine", tag_line)
    display_label = label or f"{canonical_name}#{canonical_tag}"

    await upsert_tracked_players(
        session,
        [
            {
                "puuid": puuid,
                "platform": platform.lower(),
                "label": display_label,
                "source": "custom",
                "league_points": None,
                "is_active": True,
            }
        ],
    )
    await session.commit()

    return TrackedPlayerOut(
        puuid=puuid,
        platform=platform.lower(),
        label=display_label,
        source="custom",
        league_points=None,
        is_active=True,
    )


async def crawl_high_elo_matches(
    session: AsyncSession,
    client: RiotTFTClient,
    platform: str = "tw2",
    tiers: Sequence[str] = ("challenger", "grandmaster", "master"),
    max_players: int = 12,
    matches_per_player: int = 6,
    max_concurrency: int = 4,
    include_custom_tracked: bool = True,
    commit_batch_size: int = 20,
    max_new_matches: int | None = None,
    skip_recently_crawled_hours: float = 0.0,
    on_progress: Callable[[str], None] | None = None,
) -> CrawlResult:
    """Refresh top ladder players and incrementally crawl their recent TFT matches.

    Persists matches in batches (checkpointing) so progress is never lost during
    long Master+ crawls constrained by Riot's 100 req / 2 min rate limit.
    """
    normalized_platform = platform.lower().strip()
    ladder_rows: list[dict] = []
    seen_puuids: set[str] = set()
    scanned_tiers: list[str] = []

    for tier_name, division in expand_tier_targets(tiers):
        if len(ladder_rows) >= max_players:
            break
        if division is None:
            entries = await client.get_league_entries(tier=tier_name, platform=normalized_platform)
            tier_tag = tier_name
            source_name = tier_name
        else:
            entries = await client.get_all_division_entries(
                tier=tier_name, division=division, platform=normalized_platform
            )
            tier_tag = f"{tier_name}_{division.lower()}"
            source_name = tier_tag
        scanned_tiers.append(tier_tag)
        for rank_idx, entry in enumerate(entries, start=1):
            puuid = entry.get("puuid")
            if not puuid or puuid in seen_puuids:
                continue
            seen_puuids.add(puuid)
            lp = int(entry.get("leaguePoints", 0))
            div_label = f" {division}" if division else ""
            ladder_rows.append(
                {
                    "puuid": puuid,
                    "platform": normalized_platform,
                    "label": (
                        f"{normalized_platform.upper()} {tier_name.title()}{div_label} "
                        f"#{rank_idx} ({lp} LP)"
                    ),
                    "source": source_name,
                    "league_points": lp,
                    "is_active": True,
                }
            )
            if len(ladder_rows) >= max_players:
                break

    if ladder_rows:
        await upsert_tracked_players(session, ladder_rows)
        await session.commit()

    target_puuids = [row["puuid"] for row in ladder_rows]

    if include_custom_tracked:
        custom_players = await list_tracked_players(
            session, platform=normalized_platform, source="custom", active_only=True
        )
        for cp in custom_players:
            if cp.puuid not in seen_puuids:
                seen_puuids.add(cp.puuid)
                target_puuids.append(cp.puuid)

    if skip_recently_crawled_hours > 0 and target_puuids:
        cutoff = datetime.now(UTC) - timedelta(hours=skip_recently_crawled_hours)
        existing_tracked = await list_tracked_players(
            session, platform=normalized_platform, active_only=True, limit=25000
        )
        recently_crawled = {
            p.puuid
            for p in existing_tracked
            if p.last_crawled_at is not None and p.last_crawled_at >= cutoff
        }
        before_skip = len(target_puuids)
        target_puuids = [puuid for puuid in target_puuids if puuid not in recently_crawled]
        if on_progress and before_skip != len(target_puuids):
            on_progress(
                f"[{normalized_platform.upper()}] Skipped {before_skip - len(target_puuids)} "
                f"players already crawled within {skip_recently_crawled_hours:g}h."
            )

    if on_progress:
        on_progress(
            f"[{normalized_platform.upper()}] Collecting match IDs for "
            f"{len(target_puuids)} players ({', '.join(scanned_tiers)})..."
        )

    semaphore = asyncio.Semaphore(max_concurrency)

    async def fetch_ids(puuid: str) -> list[str]:
        async with semaphore:
            return await client.get_match_ids_by_puuid(
                puuid, count=matches_per_player, platform=normalized_platform
            )

    per_player_ids = await asyncio.gather(*(fetch_ids(puuid) for puuid in target_puuids))
    raw_refs = sum(len(ids) for ids in per_player_ids)
    unique_ids = deduplicate_match_ids(per_player_ids)

    existing_ids = await get_existing_match_ids(session, unique_ids)
    new_match_ids = [mid for mid in unique_ids if mid not in existing_ids]
    if max_new_matches is not None:
        new_match_ids = new_match_ids[:max_new_matches]

    if on_progress:
        on_progress(
            f"[{normalized_platform.upper()}] {len(unique_ids)} unique matches found "
            f"({len(existing_ids)} already stored, fetching {len(new_match_ids)} new)..."
        )

    async def fetch_match_safe(match_id: str) -> dict | None:
        async with semaphore:
            try:
                return await client.get_match(match_id, platform=normalized_platform)
            except RiotNotFoundError:
                return None

    fallback_patch = await get_latest_ddragon_patch(session)
    elo_bucket = infer_elo_bucket(tiers)

    newly_synced = 0
    added_participants = 0

    # Fetch and commit in batches so progress is checkpointed continuously
    for start in range(0, len(new_match_ids), commit_batch_size):
        batch_ids = new_match_ids[start : start + commit_batch_size]
        batch_payloads = await asyncio.gather(*(fetch_match_safe(mid) for mid in batch_ids))
        for payload in batch_payloads:
            if payload is None:
                continue
            newly_synced += 1
            added_participants += len(payload.get("info", {}).get("participants", []))
            await save_match_payload(
                session,
                payload,
                fallback_patch=fallback_patch,
                elo_bucket=elo_bucket,
            )
        await session.commit()
        if on_progress:
            on_progress(
                f"[{normalized_platform.upper()}] Checkpointed "
                f"{newly_synced}/{len(new_match_ids)} matches ({added_participants} boards)..."
            )

    await mark_tracked_players_crawled(session, target_puuids)
    await session.commit()

    return CrawlResult(
        platform=normalized_platform,
        tiers_scanned=scanned_tiers,
        players_scanned=len(target_puuids),
        raw_match_id_refs=raw_refs,
        unique_match_ids=len(unique_ids),
        newly_synced_matches=newly_synced,
        skipped_existing_matches=len(existing_ids),
        newly_added_participants=added_participants,
    )
