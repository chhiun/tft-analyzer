import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.cdragon import TeamPlannerEntry
from app.clients.ddragon import StaticAssetEntry
from app.db.models import (
    Match,
    Participant,
    PatchRelease,
    Player,
    StaticAsset,
    TeamPlannerCode,
    TrackedPlayer,
)


@dataclass(frozen=True)
class BilingualEntity:
    category: str  # "champion" | "trait" | "item"
    api_id: str
    en_name: str
    zh_tw_name: str
    icon_url: str | None

_PATCH_RE = re.compile(r"\b(\d+\.\d+)\b")


def extract_patch_from_version(game_version: str, fallback_patch: str = "unknown") -> str:
    """Extract normalized major.minor patch (e.g. '16.24') from Riot game_version or fallback."""
    match = _PATCH_RE.search(game_version or "")
    if match:
        return match.group(1)
    fallback_match = _PATCH_RE.search(fallback_patch or "")
    if fallback_match:
        return fallback_match.group(1)
    return fallback_patch or "unknown"


def extract_platform_from_match_id(match_id: str) -> str:
    """Extract lowercase platform prefix from a match_id such as 'TW2_471747628' -> 'tw2'."""
    if "_" in match_id:
        return match_id.split("_", 1)[0].lower()
    return "unknown"


async def get_latest_ddragon_patch(session: AsyncSession) -> str:
    """Return latest normalized patch (e.g. '16.24') from static_assets if synced."""
    stmt = select(func.max(StaticAsset.ddragon_version))
    ver = (await session.execute(stmt)).scalar_one_or_none()
    if not ver:
        return "unknown"
    return extract_patch_from_version(str(ver))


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
    chunk_size: int = 2000,
) -> set[str]:
    """Return the subset of match_ids that are already stored in PostgreSQL."""
    if not match_ids:
        return set()
    existing: set[str] = set()
    for idx in range(0, len(match_ids), chunk_size):
        chunk = match_ids[idx : idx + chunk_size]
        stmt = select(Match.match_id).where(Match.match_id.in_(chunk))
        result = await session.execute(stmt)
        existing.update(result.scalars().all())
    return existing


async def save_match_payload(
    session: AsyncSession,
    payload: dict[str, Any],
    fallback_patch: str = "unknown",
    elo_bucket: str = "unknown",
) -> None:
    """Persist a single Riot tft-match-v1 JSON payload into matches + participants."""
    metadata = payload.get("metadata", {})
    info = payload.get("info", {})
    match_id = metadata["match_id"]
    game_version = str(info.get("game_version", ""))

    match_stmt = (
        pg_insert(Match)
        .values(
            match_id=match_id,
            platform=extract_platform_from_match_id(match_id),
            patch=extract_patch_from_version(game_version, fallback_patch=fallback_patch),
            elo_bucket=elo_bucket,
            game_datetime=int(info.get("game_datetime", 0)),
            game_version=game_version,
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


async def upsert_tracked_players(
    session: AsyncSession,
    players: list[dict[str, Any]],
    chunk_size: int = 500,
) -> None:
    """Insert or update tracked high-elo or custom streamer players in safe batches."""
    if not players:
        return
    deduped = {p["puuid"]: p for p in players}
    rows = list(deduped.values())
    for idx in range(0, len(rows), chunk_size):
        batch = rows[idx : idx + chunk_size]
        stmt = pg_insert(TrackedPlayer).values(batch)
        stmt = stmt.on_conflict_do_update(
            index_elements=[TrackedPlayer.puuid],
            set_={
                "platform": stmt.excluded.platform,
                "label": stmt.excluded.label,
                "source": stmt.excluded.source,
                "league_points": stmt.excluded.league_points,
                "is_active": stmt.excluded.is_active,
                "updated_at": func.now(),
            },
        )
        await session.execute(stmt)


async def list_tracked_players(
    session: AsyncSession,
    platform: str | None = None,
    source: str | None = None,
    active_only: bool = True,
    limit: int = 100,
) -> list[TrackedPlayer]:
    stmt = select(TrackedPlayer)
    if platform:
        stmt = stmt.where(TrackedPlayer.platform == platform.lower())
    if source:
        stmt = stmt.where(TrackedPlayer.source == source.lower())
    if active_only:
        stmt = stmt.where(TrackedPlayer.is_active.is_(True))
    stmt = stmt.order_by(
        TrackedPlayer.league_points.desc().nullslast(),
        TrackedPlayer.updated_at.desc(),
    ).limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def mark_tracked_players_crawled(
    session: AsyncSession,
    puuids: list[str],
    chunk_size: int = 2000,
) -> None:
    if not puuids:
        return
    now = datetime.now(UTC)
    for idx in range(0, len(puuids), chunk_size):
        chunk = puuids[idx : idx + chunk_size]
        stmt = (
            TrackedPlayer.__table__.update()
            .where(TrackedPlayer.puuid.in_(chunk))
            .values(last_crawled_at=now)
        )
        await session.execute(stmt)


async def get_warehouse_stats(session: AsyncSession) -> dict[str, int]:
    """Return high-level counts of stored matches, participants, and tracked players."""
    total_matches = (await session.execute(select(func.count(Match.match_id)))).scalar_one()
    ranked_matches = (
        await session.execute(select(func.count(Match.match_id)).where(Match.queue_id == 1100))
    ).scalar_one()
    total_participants = (
        await session.execute(select(func.count()).select_from(Participant))
    ).scalar_one()
    tracked_count = (
        await session.execute(
            select(func.count(TrackedPlayer.puuid)).where(TrackedPlayer.is_active.is_(True))
        )
    ).scalar_one()
    return {
        "total_matches": int(total_matches),
        "ranked_matches": int(ranked_matches),
        "total_participants": int(total_participants),
        "tracked_players": int(tracked_count),
    }


async def get_ranked_meta_boards(
    session: AsyncSession,
    tft_set_number: int | None = None,
    patch: str | None = None,
    platform: str | None = None,
    elo_buckets: list[str] | None = None,
    limit: int = 30000,
) -> tuple[int | None, list[Participant]]:
    """Load recent Ranked TFT (queue_id=1100) participant boards for meta analysis.

    Supports filtering by tft_set_number, normalized patch (e.g. '16.24'),
    platform ('tw2' / 'na1'), and elo_buckets (e.g. ['master_plus', 'diamond']).
    """
    resolved_set = tft_set_number
    if resolved_set is None:
        latest_set_stmt = select(func.max(Match.tft_set_number)).where(Match.queue_id == 1100)
        resolved_set = (await session.execute(latest_set_stmt)).scalar_one_or_none()
        if resolved_set is None:
            return None, []

    stmt = (
        select(Participant)
        .join(Match, Participant.match_id == Match.match_id)
        .where(Match.queue_id == 1100, Match.tft_set_number == resolved_set)
    )
    if patch:
        stmt = stmt.where(Match.patch == patch)
    if platform:
        stmt = stmt.where(Match.platform == platform.lower())
    if elo_buckets:
        stmt = stmt.where(Match.elo_bucket.in_(elo_buckets))

    stmt = stmt.order_by(Match.game_datetime.desc()).limit(limit)
    result = await session.execute(stmt)
    return int(resolved_set), list(result.scalars().all())


async def upsert_team_planner_codes(
    session: AsyncSession,
    entries: list[TeamPlannerEntry],
    chunk_size: int = 300,
) -> None:
    """Batch upsert champion -> Team Planner Code mappings into PostgreSQL."""
    if not entries:
        return
    deduped = {(e.tft_set, e.character_id): e for e in entries}
    rows = [
        {
            "tft_set": e.tft_set,
            "character_id": e.character_id,
            "planner_code": e.planner_code,
            "display_name": e.display_name,
        }
        for e in deduped.values()
    ]
    for idx in range(0, len(rows), chunk_size):
        batch = rows[idx : idx + chunk_size]
        stmt = pg_insert(TeamPlannerCode).values(batch)
        stmt = stmt.on_conflict_do_update(
            index_elements=[TeamPlannerCode.tft_set, TeamPlannerCode.character_id],
            set_={
                "planner_code": stmt.excluded.planner_code,
                "display_name": stmt.excluded.display_name,
                "updated_at": func.now(),
            },
        )
        await session.execute(stmt)


async def get_team_planner_mapping(
    session: AsyncSession,
    tft_set: str,
) -> dict[str, int]:
    """Return mapping of character_id -> integer planner_code for a given set (e.g. 'TFTSet18')."""
    stmt = select(TeamPlannerCode.character_id, TeamPlannerCode.planner_code).where(
        TeamPlannerCode.tft_set == tft_set
    )
    result = await session.execute(stmt)
    return {cid: int(code) for cid, code in result.all()}


def _normalize_en_key(name: str) -> str:
    cleaned = name.replace("\u2019", "'").replace("\u2018", "'").replace("\xa0", " ")
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    return re.sub(r"[^a-z0-9]", "", cleaned.lower())


async def get_bilingual_entity_lookup(
    session: AsyncSession,
) -> dict[tuple[str, str], BilingualEntity]:
    """Build (category, normalized_en_name) -> BilingualEntity bridging en_US to zh_TW + icons."""
    en_rows = (
        await session.execute(
            select(
                StaticAsset.category,
                StaticAsset.api_id,
                StaticAsset.display_name,
                StaticAsset.icon_url,
            ).where(StaticAsset.locale == "en_US")
        )
    ).all()

    zh_rows = (
        await session.execute(
            select(
                StaticAsset.category,
                StaticAsset.api_id,
                StaticAsset.display_name,
                StaticAsset.icon_url,
            ).where(StaticAsset.locale == "zh_TW")
        )
    ).all()

    zh_by_key: dict[tuple[str, str], tuple[str, str | None]] = {
        (cat, aid): (name, icon) for cat, aid, name, icon in zh_rows
    }

    lookup: dict[tuple[str, str], BilingualEntity] = {}
    for cat, aid, en_name, en_icon in en_rows:
        norm = _normalize_en_key(en_name)
        if not norm:
            continue
        zh_name, zh_icon = zh_by_key.get((cat, aid), (en_name, en_icon))
        entity = BilingualEntity(
            category=cat,
            api_id=aid,
            en_name=en_name,
            zh_tw_name=zh_name,
            icon_url=zh_icon or en_icon,
        )
        # Prefer Set 19 / newer entries if duplicate champion names exist across variants
        existing = lookup.get((cat, norm))
        if existing is None or "19" in aid:
            lookup[(cat, norm)] = entity

    return lookup


async def upsert_patch_release(
    session: AsyncSession,
    patch_tag: str,
    base_patch: str,
    title: str,
    is_hotfix: bool,
    released_at: datetime,
    source_url: str,
    content_hash: str,
    changes: list[dict[str, Any]],
    raw_summary: str = "",
) -> str:
    """Upsert a patch or hotfix release and return 'created', 'updated', or 'unchanged'."""
    existing = await session.get(PatchRelease, patch_tag)
    if existing is None:
        session.add(
            PatchRelease(
                patch_tag=patch_tag,
                base_patch=base_patch,
                title=title,
                is_hotfix=is_hotfix,
                released_at=released_at,
                source_url=source_url,
                content_hash=content_hash,
                changes=changes,
                raw_summary=raw_summary,
            )
        )
        return "created"

    if existing.content_hash == content_hash and existing.changes == changes:
        return "unchanged"

    existing.base_patch = base_patch
    existing.title = title
    existing.is_hotfix = is_hotfix
    existing.released_at = released_at
    existing.source_url = source_url
    existing.content_hash = content_hash
    existing.changes = changes
    existing.raw_summary = raw_summary
    return "updated"


async def list_patch_releases(session: AsyncSession, limit: int = 20) -> list[PatchRelease]:
    stmt = (
        select(PatchRelease)
        .order_by(PatchRelease.released_at.desc(), PatchRelease.is_hotfix.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_patch_release(session: AsyncSession, patch_tag: str) -> PatchRelease | None:
    return await session.get(PatchRelease, patch_tag)
