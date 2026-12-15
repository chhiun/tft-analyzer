from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.redis_cache import (
    RedisCache,
    get_redis_cache,
    make_player_cache_pattern,
    make_summary_cache_key,
)
from app.clients.cdragon import CommunityDragonClient
from app.clients.ddragon import DataDragonClient
from app.clients.patch_notes import RiotPatchNotesClient
from app.clients.riot import RiotAPIError, RiotAuthError, RiotNotFoundError, RiotTFTClient
from app.config import get_settings
from app.db.repository import (
    get_bilingual_entity_lookup,
    get_patch_release,
    get_player_by_riot_id,
    get_ranked_meta_boards,
    get_recent_player_matches,
    get_static_asset_lookup,
    get_team_planner_mapping,
    get_warehouse_stats,
    list_patch_releases,
    list_tracked_players,
)
from app.db.session import get_db_session
from app.services.crawler import (
    CrawlResult,
    TrackedPlayerOut,
    add_custom_tracked_player,
    crawl_high_elo_matches,
)
from app.services.meta_analyzer import (
    MetaTierListResponse,
    SpecialItemsResponse,
    analyze_meta_comps,
    analyze_special_items,
)
from app.services.patch_parser import (
    PatchChangeEntry,
    PatchReleaseOut,
    PatchSyncResult,
    parse_plain_hotfix_text,
    render_patch_markdown,
    sync_latest_patch_notes,
)
from app.services.static_data import StaticSyncResult, sync_static_assets
from app.services.summary import PlayerSummary, build_player_summary_from_participants
from app.services.sync import SyncResult, sync_player_matches
from app.services.team_code import (
    DecodedTeamCode,
    TeamPlannerSyncResult,
    decode_team_code,
    encode_team_code,
    format_set_id,
    sync_team_planner_codes,
)

router = APIRouter()

DBSession = Annotated[AsyncSession, Depends(get_db_session)]
CacheDep = Annotated[RedisCache, Depends(get_redis_cache)]


class MatchListItem(BaseModel):
    match_id: str
    game_datetime: int
    tft_set_number: int
    queue_id: int
    placement: int
    level: int
    gold_left: int
    last_round: int
    total_damage_to_players: int


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/api/static/sync", response_model=StaticSyncResult)
async def sync_static_dictionary(
    session: DBSession,
    cache: CacheDep,
    locale: str = Query(default="zh_TW"),
) -> StaticSyncResult:
    """Download latest TFT champion/trait/item names & icons from Riot Data Dragon."""
    try:
        async with DataDragonClient() as client:
            result = await sync_static_assets(session=session, client=client, locale=locale)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch Data Dragon: {exc}") from exc

    # Clear cached summaries so updated display names/icons take effect immediately
    await cache.delete_by_pattern("tft:summary:*")
    return result


@router.post("/api/players/{platform}/{game_name}/{tag_line}/sync", response_model=SyncResult)
async def sync_player(
    platform: str,
    game_name: str,
    tag_line: str,
    session: DBSession,
    cache: CacheDep,
    count: int = Query(default=20, ge=1, le=50),
) -> SyncResult:
    """Incrementally fetch and store recent TFT matches in PostgreSQL."""
    settings = get_settings()
    if not settings.riot_api_key:
        raise HTTPException(status_code=500, detail="RIOT_API_KEY is not configured in .env")

    try:
        async with RiotTFTClient(api_key=settings.riot_api_key) as client:
            result = await sync_player_matches(
                session=session,
                client=client,
                game_name=game_name,
                tag_line=tag_line,
                platform=platform,
                count=count,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RiotNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RiotAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RiotAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Invalidate stale cached summaries for this player whenever new matches arrive
    if result.newly_synced > 0:
        await cache.delete_by_pattern(make_player_cache_pattern(platform, result.puuid))

    return result


@router.get("/api/players/{platform}/{game_name}/{tag_line}/summary", response_model=PlayerSummary)
async def get_player_summary(
    platform: str,
    game_name: str,
    tag_line: str,
    response: Response,
    session: DBSession,
    cache: CacheDep,
    limit: int = Query(default=20, ge=1, le=100),
    locale: str = Query(default="zh_TW"),
) -> PlayerSummary:
    """Compute personal TFT summary with Redis caching (Cache-Aside pattern)."""
    player = await get_player_by_riot_id(session, game_name, tag_line, platform)
    if player is None:
        raise HTTPException(
            status_code=404,
            detail="Player not found in database. Call POST /sync first to import matches.",
        )

    cache_key = make_summary_cache_key(platform, player.puuid, limit, locale)
    cached = await cache.get_json(cache_key)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return PlayerSummary.model_validate(cached)

    rows = await get_recent_player_matches(session, player.puuid, limit=limit)
    asset_lookup = await get_static_asset_lookup(session, locale=locale)
    participants = [participant for participant, _ in rows]
    summary = build_player_summary_from_participants(participants, asset_lookup=asset_lookup)

    await cache.set_json(cache_key, summary.model_dump())
    response.headers["X-Cache"] = "MISS"
    return summary


@router.get(
    "/api/players/{platform}/{game_name}/{tag_line}/matches",
    response_model=list[MatchListItem],
)
async def list_player_matches(
    platform: str,
    game_name: str,
    tag_line: str,
    session: DBSession,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[MatchListItem]:
    """Return a player's synced recent matches directly from PostgreSQL."""
    player = await get_player_by_riot_id(session, game_name, tag_line, platform)
    if player is None:
        raise HTTPException(
            status_code=404,
            detail="Player not found in database. Call POST /sync first to import matches.",
        )

    rows = await get_recent_player_matches(session, player.puuid, limit=limit)
    return [
        MatchListItem(
            match_id=match.match_id,
            game_datetime=match.game_datetime,
            tft_set_number=match.tft_set_number,
            queue_id=match.queue_id,
            placement=participant.placement,
            level=participant.level,
            gold_left=participant.gold_left,
            last_round=participant.last_round,
            total_damage_to_players=participant.total_damage_to_players,
        )
        for participant, match in rows
    ]


class TrackPlayerRequest(BaseModel):
    platform: str = "tw2"
    game_name: str
    tag_line: str
    label: str | None = None


@router.get("/api/stats/warehouse")
async def warehouse_stats(session: DBSession) -> dict[str, int]:
    """Return total stored matches, ranked matches, participants, and tracked players."""
    return await get_warehouse_stats(session)


@router.get("/api/tracked-players", response_model=list[TrackedPlayerOut])
async def get_tracked_players(
    session: DBSession,
    platform: str | None = Query(default=None),
    source: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[TrackedPlayerOut]:
    """List tracked high-elo ladder players and custom pros/streamers."""
    players = await list_tracked_players(
        session, platform=platform, source=source, active_only=True, limit=limit
    )
    return [
        TrackedPlayerOut(
            puuid=p.puuid,
            platform=p.platform,
            label=p.label,
            source=p.source,
            league_points=p.league_points,
            is_active=p.is_active,
        )
        for p in players
    ]


@router.post("/api/tracked-players", response_model=TrackedPlayerOut)
async def track_custom_player(
    body: TrackPlayerRequest,
    session: DBSession,
) -> TrackedPlayerOut:
    """Add a specific pro player or streamer to the tracked dataset roster."""
    settings = get_settings()
    if not settings.riot_api_key:
        raise HTTPException(status_code=500, detail="RIOT_API_KEY is not configured in .env")

    try:
        async with RiotTFTClient(api_key=settings.riot_api_key) as client:
            return await add_custom_tracked_player(
                session=session,
                client=client,
                game_name=body.game_name,
                tag_line=body.tag_line,
                platform=body.platform,
                label=body.label,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RiotNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RiotAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/crawl/high-elo", response_model=CrawlResult)
async def trigger_high_elo_crawl(
    session: DBSession,
    cache: CacheDep,
    platform: str = Query(default="tw2"),
    max_players: int = Query(default=12, ge=1, le=50),
    matches_per_player: int = Query(default=6, ge=1, le=20),
) -> CrawlResult:
    """Incrementally crawl recent matches from top Challenger/GM/Master & tracked players."""
    settings = get_settings()
    if not settings.riot_api_key:
        raise HTTPException(status_code=500, detail="RIOT_API_KEY is not configured in .env")

    try:
        async with RiotTFTClient(api_key=settings.riot_api_key) as client:
            result = await crawl_high_elo_matches(
                session=session,
                client=client,
                platform=platform,
                max_players=max_players,
                matches_per_player=matches_per_player,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RiotAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RiotAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if result.newly_synced_matches > 0:
        await cache.delete_by_pattern("tft:meta:*")
    return result


ELO_FILTER_BUCKETS: dict[str, list[str] | None] = {
    "all": None,
    "emerald_plus": ["master_plus", "diamond", "emerald"],
    "diamond_plus": ["master_plus", "diamond"],
    "master_plus": ["master_plus"],
}


@router.get("/api/meta/tier-list", response_model=MetaTierListResponse)
async def get_meta_tier_list(
    response: Response,
    session: DBSession,
    cache: CacheDep,
    locale: str = Query(default="zh_TW"),
    min_cluster_size: int = Query(default=6, ge=2, le=100),
    tft_set: int | None = Query(default=None),
    patch: str | None = Query(default=None),
    platform: str | None = Query(default=None),
    min_elo: str = Query(
        default="emerald_plus", pattern="^(all|emerald_plus|diamond_plus|master_plus)$"
    ),
) -> MetaTierListResponse:
    """Return data-driven TFT comp Tier List clustered from stored ranked boards."""
    cache_key = (
        f"tft:meta:tier:{tft_set or 'latest'}:{patch or 'all'}:"
        f"{platform or 'all'}:{min_elo}:{min_cluster_size}:{locale}"
    )
    cached = await cache.get_json(cache_key)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return MetaTierListResponse.model_validate(cached)

    resolved_set, boards = await get_ranked_meta_boards(
        session,
        tft_set_number=tft_set,
        patch=patch,
        platform=platform,
        elo_buckets=ELO_FILTER_BUCKETS[min_elo],
    )
    asset_lookup = await get_static_asset_lookup(session, locale=locale)
    planner_map = (
        await get_team_planner_mapping(session, format_set_id(resolved_set))
        if resolved_set is not None
        else {}
    )
    tier_list, _, _ = analyze_meta_comps(
        boards,
        asset_lookup=asset_lookup,
        tft_set_number=resolved_set,
        min_cluster_size=min_cluster_size,
        planner_code_map=planner_map,
    )
    await cache.set_json(cache_key, tier_list.model_dump())
    response.headers["X-Cache"] = "MISS"
    return tier_list


@router.get("/api/meta/special-items", response_model=SpecialItemsResponse)
async def get_special_item_recommendations(
    response: Response,
    session: DBSession,
    cache: CacheDep,
    category: str = Query(default="all", pattern="^(all|artifact|emblem)$"),
    locale: str = Query(default="zh_TW"),
    min_games: int = Query(default=3, ge=1, le=50),
    tft_set: int | None = Query(default=None),
    patch: str | None = Query(default=None),
    platform: str | None = Query(default=None),
    min_elo: str = Query(
        default="emerald_plus", pattern="^(all|emerald_plus|diamond_plus|master_plus)$"
    ),
) -> SpecialItemsResponse:
    """Return Artifact & Emblem placement stats plus best holders/comps by placement Delta."""
    cache_key = (
        f"tft:meta:special:{category}:{tft_set or 'latest'}:{patch or 'all'}:"
        f"{platform or 'all'}:{min_elo}:{min_games}:{locale}"
    )
    cached = await cache.get_json(cache_key)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return SpecialItemsResponse.model_validate(cached)

    resolved_set, boards = await get_ranked_meta_boards(
        session,
        tft_set_number=tft_set,
        patch=patch,
        platform=platform,
        elo_buckets=ELO_FILTER_BUCKETS[min_elo],
    )
    asset_lookup = await get_static_asset_lookup(session, locale=locale)
    result = analyze_special_items(
        boards,
        asset_lookup=asset_lookup,
        tft_set_number=resolved_set,
        category=category,
        min_item_games=min_games,
    )
    await cache.set_json(cache_key, result.model_dump())
    response.headers["X-Cache"] = "MISS"
    return result


class TeamCodeEncodeRequest(BaseModel):
    tft_set: int | str
    character_ids: list[str]


class TeamCodeEncodeResponse(BaseModel):
    tft_set: str
    team_code: str


class TeamCodeDecodeRequest(BaseModel):
    team_code: str
    locale: str = "zh_TW"


@router.post("/api/static/team-planner/sync", response_model=TeamPlannerSyncResult)
async def sync_team_planner(
    session: DBSession,
    cache: CacheDep,
) -> TeamPlannerSyncResult:
    """Sync official CommunityDragon champion -> Team Planner Code mappings."""
    try:
        async with CommunityDragonClient() as client:
            result = await sync_team_planner_codes(session=session, client=client)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Failed to fetch CommunityDragon: {exc}"
        ) from exc

    await cache.delete_by_pattern("tft:meta:tier:*")
    return result


@router.post("/api/team-code/encode", response_model=TeamCodeEncodeResponse)
async def encode_planner_code(
    body: TeamCodeEncodeRequest,
    session: DBSession,
) -> TeamCodeEncodeResponse:
    """Encode up to 10 champion IDs into an in-game TFT v2 Team Planner Code."""
    tft_set = format_set_id(body.tft_set)
    mapping = await get_team_planner_mapping(session, tft_set)
    if not mapping:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No Team Planner code mapping found for {tft_set}. "
                "Call POST /api/static/team-planner/sync first."
            ),
        )
    try:
        code = encode_team_code(body.character_ids, mapping, tft_set, strict=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not code:
        raise HTTPException(status_code=400, detail="Provide at least one valid champion ID.")
    return TeamCodeEncodeResponse(tft_set=tft_set, team_code=code)


@router.post("/api/team-code/decode", response_model=DecodedTeamCode)
async def decode_planner_code(
    body: TeamCodeDecodeRequest,
    session: DBSession,
) -> DecodedTeamCode:
    """Decode an in-game TFT v2 Team Planner Code into champion IDs & localized names."""
    cleaned = body.team_code.strip()
    if len(cleaned) < 39 or not cleaned.startswith("02"):
        raise HTTPException(status_code=400, detail="Invalid v2 Team Planner Code format.")
    tft_set = cleaned[32:]
    mapping = await get_team_planner_mapping(session, tft_set)
    asset_lookup = await get_static_asset_lookup(session, locale=body.locale)
    try:
        return decode_team_code(cleaned, mapping, asset_lookup=asset_lookup)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ParseHotfixTextRequest(BaseModel):
    raw_text: str


@router.post("/api/patches/sync", response_model=PatchSyncResult)
async def sync_us_patch_notes(
    session: DBSession,
    max_articles: int = Query(default=1, ge=1, le=5),
) -> PatchSyncResult:
    """Scrape latest US Riot TFT patch notes & Mid-Patch Updates (hotfixes) with bilingual icons."""
    try:
        async with RiotPatchNotesClient() as client:
            return await sync_latest_patch_notes(
                session=session, client=client, max_articles=max_articles
            )
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Failed to sync patch notes: {exc}") from exc


@router.get("/api/patches", response_model=list[PatchReleaseOut])
async def get_patch_releases(
    session: DBSession,
    limit: int = Query(default=20, ge=1, le=50),
) -> list[PatchReleaseOut]:
    """List all synced official patches and hotfixes newest-first."""
    rows = await list_patch_releases(session, limit=limit)
    return [
        PatchReleaseOut(
            patch_tag=r.patch_tag,
            base_patch=r.base_patch,
            title=r.title,
            is_hotfix=r.is_hotfix,
            released_at=r.released_at,
            source_url=r.source_url,
            content_hash=r.content_hash,
            changes=[PatchChangeEntry.model_validate(c) for c in r.changes],
            raw_summary=r.raw_summary,
        )
        for r in rows
    ]


@router.get("/api/patches/{patch_tag}", response_model=PatchReleaseOut)
async def get_single_patch_release(
    patch_tag: str,
    session: DBSession,
) -> PatchReleaseOut:
    """Return structured bilingual balance changes with icons for a single patch/hotfix."""
    r = await get_patch_release(session, patch_tag)
    if r is None:
        raise HTTPException(status_code=404, detail=f"Patch release '{patch_tag}' not found.")
    return PatchReleaseOut(
        patch_tag=r.patch_tag,
        base_patch=r.base_patch,
        title=r.title,
        is_hotfix=r.is_hotfix,
        released_at=r.released_at,
        source_url=r.source_url,
        content_hash=r.content_hash,
        changes=[PatchChangeEntry.model_validate(c) for c in r.changes],
        raw_summary=r.raw_summary,
    )


@router.get("/api/patches/{patch_tag}/markdown", response_class=PlainTextResponse)
async def export_patch_markdown(
    patch_tag: str,
    session: DBSession,
) -> PlainTextResponse:
    """Export an illustrated Traditional Chinese Markdown report for a patch or hotfix."""
    release = await get_single_patch_release(patch_tag, session)
    return PlainTextResponse(content=render_patch_markdown(release), media_type="text/markdown")


@router.post("/api/patches/parse-text", response_model=list[PatchChangeEntry])
async def parse_manual_hotfix_text(
    body: ParseHotfixTextRequest,
    session: DBSession,
) -> list[PatchChangeEntry]:
    """Translate & attach official icons to manually pasted English hotfix notes (e.g. X posts)."""
    lookup = await get_bilingual_entity_lookup(session)
    return parse_plain_hotfix_text(body.raw_text, lookup)
