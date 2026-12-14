from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ddragon import DataDragonClient
from app.clients.riot import RiotAPIError, RiotAuthError, RiotNotFoundError, RiotTFTClient
from app.config import get_settings
from app.db.repository import (
    get_player_by_riot_id,
    get_recent_player_matches,
    get_static_asset_lookup,
)
from app.db.session import get_db_session
from app.services.static_data import StaticSyncResult, sync_static_assets
from app.services.summary import PlayerSummary, build_player_summary_from_participants
from app.services.sync import SyncResult, sync_player_matches

router = APIRouter()

DBSession = Annotated[AsyncSession, Depends(get_db_session)]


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
    locale: str = Query(default="zh_TW"),
) -> StaticSyncResult:
    """Download latest TFT champion/trait/item names & icons from Riot Data Dragon."""
    try:
        async with DataDragonClient() as client:
            return await sync_static_assets(session=session, client=client, locale=locale)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch Data Dragon: {exc}") from exc


@router.post("/api/players/{platform}/{game_name}/{tag_line}/sync", response_model=SyncResult)
async def sync_player(
    platform: str,
    game_name: str,
    tag_line: str,
    session: DBSession,
    count: int = Query(default=20, ge=1, le=50),
) -> SyncResult:
    """Incrementally fetch and store recent TFT matches in PostgreSQL."""
    settings = get_settings()
    if not settings.riot_api_key:
        raise HTTPException(status_code=500, detail="RIOT_API_KEY is not configured in .env")

    try:
        async with RiotTFTClient(api_key=settings.riot_api_key) as client:
            return await sync_player_matches(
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


@router.get("/api/players/{platform}/{game_name}/{tag_line}/summary", response_model=PlayerSummary)
async def get_player_summary(
    platform: str,
    game_name: str,
    tag_line: str,
    session: DBSession,
    limit: int = Query(default=20, ge=1, le=100),
    locale: str = Query(default="zh_TW"),
) -> PlayerSummary:
    """Compute personal TFT summary directly from PostgreSQL without calling Riot API."""
    player = await get_player_by_riot_id(session, game_name, tag_line, platform)
    if player is None:
        raise HTTPException(
            status_code=404,
            detail="Player not found in database. Call POST /sync first to import matches.",
        )

    rows = await get_recent_player_matches(session, player.puuid, limit=limit)
    asset_lookup = await get_static_asset_lookup(session, locale=locale)
    participants = [participant for participant, _ in rows]
    return build_player_summary_from_participants(participants, asset_lookup=asset_lookup)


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
