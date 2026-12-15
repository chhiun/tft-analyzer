import asyncio

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.riot import RiotTFTClient
from app.db.repository import (
    get_existing_match_ids,
    get_latest_ddragon_patch,
    save_match_payload,
    upsert_player,
)


class SyncResult(BaseModel):
    puuid: str
    game_name: str
    tag_line: str
    platform: str
    requested_count: int
    total_fetched_ids: int
    newly_synced: int
    skipped_existing: int


async def sync_player_matches(
    session: AsyncSession,
    client: RiotTFTClient,
    game_name: str,
    tag_line: str,
    platform: str = "tw2",
    count: int = 20,
    max_concurrency: int = 5,
) -> SyncResult:
    """Incrementally sync a player's recent TFT matches from Riot API into PostgreSQL.

    Any match_id already stored in the database is skipped, avoiding redundant
    external API requests.
    """
    account = await client.get_account_by_riot_id(game_name, tag_line, platform=platform)
    puuid = account["puuid"]
    canonical_name = account.get("gameName", game_name)
    canonical_tag = account.get("tagLine", tag_line)

    match_ids = await client.get_match_ids_by_puuid(puuid, count=count, platform=platform)
    existing_ids = await get_existing_match_ids(session, match_ids)
    new_match_ids = [mid for mid in match_ids if mid not in existing_ids]

    # Fetch only missing matches concurrently while bounding in-flight requests.
    semaphore = asyncio.Semaphore(max_concurrency)

    async def fetch_one(match_id: str) -> dict:
        async with semaphore:
            return await client.get_match(match_id, platform=platform)

    new_payloads = await asyncio.gather(*(fetch_one(mid) for mid in new_match_ids))

    await upsert_player(
        session=session,
        puuid=puuid,
        game_name=canonical_name,
        tag_line=canonical_tag,
        platform=platform,
    )
    fallback_patch = await get_latest_ddragon_patch(session)
    for payload in new_payloads:
        await save_match_payload(
            session,
            payload,
            fallback_patch=fallback_patch,
            elo_bucket="personal",
        )

    await session.commit()

    return SyncResult(
        puuid=puuid,
        game_name=canonical_name,
        tag_line=canonical_tag,
        platform=platform.lower(),
        requested_count=count,
        total_fetched_ids=len(match_ids),
        newly_synced=len(new_payloads),
        skipped_existing=len(match_ids) - len(new_payloads),
    )
