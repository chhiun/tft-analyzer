from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ddragon import StaticAssetEntry
from app.db.models import Match, Participant, Player, StaticAsset


async def upsert_player(
    session: AsyncSession,
    puuid: str,
    game_name: str,
    tag_line: str,
    platform: str,
) -> None:
    """Insert or update a player's latest Riot ID metadata and sync timestamp."""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(Player)
        .values(
            puuid=puuid,
            game_name=game_name,
            tag_line=tag_line,
            platform=platform.lower(),
            last_synced_at=now,
        )
        .on_conflict_do_update(
            index_elements=[Player.puuid],
            set_={
                "game_name": game_name,
                "tag_line": tag_line,
                "platform": platform.lower(),
                "last_synced_at": now,
            },
        )
    )
    await session.execute(stmt)


async def get_existing_match_ids(
    session: AsyncSession,
    match_ids: list[str],
) -> set[str]:
    """Return the subset of match_ids that are already stored in PostgreSQL."""
    if not match_ids:
        return set()
    stmt = select(Match.match_id).where(Match.match_id.in_(match_ids))
    result = await session.execute(stmt)
    return set(result.scalars().all())


async def save_match_payload(
    session: AsyncSession,
    payload: dict[str, Any],
) -> None:
    """Persist a single Riot tft-match-v1 JSON payload into matches + participants."""
    metadata = payload.get("metadata", {})
    info = payload.get("info", {})
    match_id = metadata["match_id"]

    match_stmt = (
        pg_insert(Match)
        .values(
            match_id=match_id,
            game_datetime=int(info.get("game_datetime", 0)),
            game_version=str(info.get("game_version", "")),
            tft_set_number=int(info.get("tft_set_number", 0)),
            queue_id=int(info.get("queue_id", 0)),
            raw_json=payload,
        )
        .on_conflict_do_nothing(index_elements=[Match.match_id])
    )
    await session.execute(match_stmt)

    participants_data = []
    for p in info.get("participants", []):
        puuid = p.get("puuid")
        if not puuid:
            continue
        participants_data.append(
            {
                "match_id": match_id,
                "puuid": puuid,
                "placement": int(p.get("placement", 8)),
                "level": int(p.get("level", 1)),
                "gold_left": int(p.get("gold_left", 0)),
                "last_round": int(p.get("last_round", 0)),
                "total_damage_to_players": int(p.get("total_damage_to_players", 0)),
                "units": p.get("units", []),
                "traits": p.get("traits", []),
            }
        )

    if participants_data:
        part_stmt = (
            pg_insert(Participant)
            .values(participants_data)
            .on_conflict_do_nothing(index_elements=[Participant.match_id, Participant.puuid])
        )
        await session.execute(part_stmt)


async def get_player_by_riot_id(
    session: AsyncSession,
    game_name: str,
    tag_line: str,
    platform: str,
) -> Player | None:
    """Look up a previously synced player in PostgreSQL (case-insensitive Riot ID)."""
    stmt = select(Player).where(
        func.lower(Player.game_name) == game_name.lower(),
        func.lower(Player.tag_line) == tag_line.lower(),
        Player.platform == platform.lower(),
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_recent_player_matches(
    session: AsyncSession,
    puuid: str,
    limit: int = 20,
) -> list[tuple[Participant, Match]]:
    """Fetch a player's most recent matches from PostgreSQL ordered newest-first."""
    stmt = (
        select(Participant, Match)
        .join(Match, Participant.match_id == Match.match_id)
        .where(Participant.puuid == puuid)
        .order_by(Match.game_datetime.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.all())


async def upsert_static_assets(
    session: AsyncSession,
    entries: list[StaticAssetEntry],
    chunk_size: int = 300,
) -> None:
    """Batch upsert static TFT dictionary entries into PostgreSQL."""
    if not entries:
        return

    # Deduplicate by composite PK so PostgreSQL ON CONFLICT never sees duplicate keys in one batch
    deduped: dict[tuple[str, str, str], StaticAssetEntry] = {}
    for entry in entries:
        deduped[(entry.category, entry.api_id, entry.locale)] = entry

    rows = [
        {
            "category": e.category,
            "api_id": e.api_id,
            "locale": e.locale,
            "display_name": e.display_name,
            "icon_url": e.icon_url,
            "ddragon_version": e.ddragon_version,
            "extra": e.extra,
        }
        for e in deduped.values()
    ]

    for idx in range(0, len(rows), chunk_size):
        batch = rows[idx : idx + chunk_size]
        stmt = pg_insert(StaticAsset).values(batch)
        stmt = stmt.on_conflict_do_update(
            index_elements=[StaticAsset.category, StaticAsset.api_id, StaticAsset.locale],
            set_={
                "display_name": stmt.excluded.display_name,
                "icon_url": stmt.excluded.icon_url,
                "ddragon_version": stmt.excluded.ddragon_version,
                "extra": stmt.excluded.extra,
                "updated_at": func.now(),
            },
        )
        await session.execute(stmt)


async def get_static_asset_lookup(
    session: AsyncSession,
    locale: str = "zh_TW",
) -> dict[tuple[str, str], tuple[str, str | None]]:
    """Load a dictionary mapping (category, api_id) -> (display_name, icon_url)."""
    stmt = select(
        StaticAsset.category,
        StaticAsset.api_id,
        StaticAsset.display_name,
        StaticAsset.icon_url,
    ).where(StaticAsset.locale == locale)
    result = await session.execute(stmt)
    return {
        (category, api_id): (display_name, icon_url)
        for category, api_id, display_name, icon_url in result.all()
    }
