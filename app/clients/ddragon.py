from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class StaticAssetEntry:
    category: str  # "champion" | "trait" | "item"
    api_id: str
    locale: str
    display_name: str
    icon_url: str | None
    ddragon_version: str
    extra: dict[str, Any]


class DataDragonClient:
    """Async client for Riot's official Data Dragon TFT static assets."""

    BASE_URL = "https://ddragon.leagueoflegends.com"

    def __init__(self, timeout: float = 20.0) -> None:
        self._client = httpx.AsyncClient(timeout=timeout)

    async def __aenter__(self) -> "DataDragonClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def get_latest_version(self) -> str:
        resp = await self._client.get(f"{self.BASE_URL}/api/versions.json")
        resp.raise_for_status()
        versions: list[str] = resp.json()
        return versions[0]

    def _build_icon_url(self, version: str, image_info: dict[str, Any] | None) -> str | None:
        if not image_info:
            return None
        group = image_info.get("group")
        filename = image_info.get("icon") or image_info.get("full")
        if not group or not filename:
            return None
        return f"{self.BASE_URL}/cdn/{version}/img/{group}/{filename}"

    async def _fetch_data_file(
        self, version: str, locale: str, filename: str
    ) -> dict[str, dict[str, Any]]:
        url = f"{self.BASE_URL}/cdn/{version}/data/{locale}/{filename}"
        resp = await self._client.get(url)
        resp.raise_for_status()
        return resp.json().get("data", {})

    async def fetch_tft_assets(
        self,
        locale: str = "zh_TW",
        version: str | None = None,
    ) -> tuple[str, list[StaticAssetEntry]]:
        """Fetch champions, traits, and items for the specified Data Dragon version & locale."""
        resolved_version = version or await self.get_latest_version()

        champions_raw = await self._fetch_data_file(resolved_version, locale, "tft-champion.json")
        traits_raw = await self._fetch_data_file(resolved_version, locale, "tft-trait.json")
        items_raw = await self._fetch_data_file(resolved_version, locale, "tft-item.json")

        entries: list[StaticAssetEntry] = []

        for key, item in champions_raw.items():
            api_id = str(item.get("id") or key)
            name = str(item.get("name") or api_id)
            entries.append(
                StaticAssetEntry(
                    category="champion",
                    api_id=api_id,
                    locale=locale,
                    display_name=name,
                    icon_url=self._build_icon_url(resolved_version, item.get("image")),
                    ddragon_version=resolved_version,
                    extra={"tier": item.get("tier"), "cost": item.get("cost")},
                )
            )

        for key, item in traits_raw.items():
            api_id = str(item.get("id") or key)
            name = str(item.get("name") or api_id)
            entries.append(
                StaticAssetEntry(
                    category="trait",
                    api_id=api_id,
                    locale=locale,
                    display_name=name,
                    icon_url=self._build_icon_url(resolved_version, item.get("image")),
                    ddragon_version=resolved_version,
                    extra={},
                )
            )

        for key, item in items_raw.items():
            api_id = str(item.get("id") or key)
            name = str(item.get("name") or api_id)
            entries.append(
                StaticAssetEntry(
                    category="item",
                    api_id=api_id,
                    locale=locale,
                    display_name=name,
                    icon_url=self._build_icon_url(resolved_version, item.get("image")),
                    ddragon_version=resolved_version,
                    extra={},
                )
            )

        return resolved_version, entries
