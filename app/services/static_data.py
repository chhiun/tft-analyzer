from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ddragon import DataDragonClient
from app.db.repository import upsert_static_assets


class StaticSyncResult(BaseModel):
    ddragon_version: str
    locale: str
    champions: int
    traits: int
    items: int
    total: int


async def sync_static_assets(
    session: AsyncSession,
    client: DataDragonClient,
    locale: str = "zh_TW",
    version: str | None = None,
) -> StaticSyncResult:
    """Download TFT champion/trait/item metadata from Data Dragon and upsert into PostgreSQL."""
    resolved_version, entries = await client.fetch_tft_assets(locale=locale, version=version)
    await upsert_static_assets(session, entries)
    await session.commit()

    champions = sum(1 for e in entries if e.category == "champion")
    traits = sum(1 for e in entries if e.category == "trait")
    items = sum(1 for e in entries if e.category == "item")

    return StaticSyncResult(
        ddragon_version=resolved_version,
        locale=locale,
        champions=champions,
        traits=traits,
        items=items,
        total=len(entries),
    )
