import asyncio
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from app.clients.rate_limiter import SlidingWindowRateLimiter


@dataclass(frozen=True)
class RegionalRouting:
    """Maps a game platform (e.g. tw2) to Riot's regional clusters.

    - account_region is used by account-v1 (only: americas, asia, europe)
    - match_region is used by tft-match-v1 (americas, asia, europe, sea)
    """

    account_region: str
    match_region: str


PLATFORM_ROUTING: dict[str, RegionalRouting] = {
    # SEA / Taiwan cluster (account-v1 uses asia, tft-match-v1 uses sea)
    "tw2": RegionalRouting(account_region="asia", match_region="sea"),
    "sg2": RegionalRouting(account_region="asia", match_region="sea"),
    "vn2": RegionalRouting(account_region="asia", match_region="sea"),
    "oc1": RegionalRouting(account_region="asia", match_region="sea"),
    "ph2": RegionalRouting(account_region="asia", match_region="sea"),
    "th2": RegionalRouting(account_region="asia", match_region="sea"),
    # Asia cluster
    "kr": RegionalRouting(account_region="asia", match_region="asia"),
    "jp1": RegionalRouting(account_region="asia", match_region="asia"),
    # Americas cluster
    "na1": RegionalRouting(account_region="americas", match_region="americas"),
    "br1": RegionalRouting(account_region="americas", match_region="americas"),
    "la1": RegionalRouting(account_region="americas", match_region="americas"),
    "la2": RegionalRouting(account_region="americas", match_region="americas"),
    # Europe cluster
    "euw1": RegionalRouting(account_region="europe", match_region="europe"),
    "eun1": RegionalRouting(account_region="europe", match_region="europe"),
    "tr1": RegionalRouting(account_region="europe", match_region="europe"),
    "ru": RegionalRouting(account_region="europe", match_region="europe"),
}


class RiotAPIError(Exception):
    """Base error for Riot API failures."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"Riot API error ({status_code}): {message}")


class RiotNotFoundError(RiotAPIError):
    """Raised when Riot API returns HTTP 404."""


class RiotAuthError(RiotAPIError):
    """Raised when the Riot API key is missing, invalid, or expired (HTTP 401/403)."""


class RiotTFTClient:
    """Async Riot TFT API client with rate limiting and automatic 429 retry."""

    def __init__(
        self,
        api_key: str,
        rate_limiter: SlidingWindowRateLimiter | None = None,
        timeout: float = 15.0,
        max_retries: int = 3,
    ) -> None:
        if not api_key:
            raise ValueError("RIOT_API_KEY is required.")
        self._api_key = api_key
        self._rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            headers={"X-Riot-Token": api_key},
            timeout=timeout,
        )

    async def __aenter__(self) -> "RiotTFTClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def resolve_routing(platform: str) -> RegionalRouting:
        key = platform.lower().strip()
        if key not in PLATFORM_ROUTING:
            supported = ", ".join(sorted(PLATFORM_ROUTING))
            raise ValueError(f"Unsupported platform '{platform}'. Supported: {supported}")
        return PLATFORM_ROUTING[key]

    async def _request(self, url: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(self._max_retries + 1):
            await self._rate_limiter.acquire()
            response = await self._client.get(url, params=params)

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429 and attempt < self._max_retries:
                retry_after = float(response.headers.get("Retry-After", "2"))
                await asyncio.sleep(retry_after)
                continue

            if response.status_code in (401, 403):
                raise RiotAuthError(
                    response.status_code,
                    "Invalid or expired RIOT_API_KEY (Dev keys expire every 24 hours).",
                )

            if response.status_code == 404:
                raise RiotNotFoundError(404, f"Resource not found: {url}")

            raise RiotAPIError(response.status_code, response.text)

        raise RiotAPIError(429, "Exceeded maximum retries due to Riot API rate limits.")

    async def get_account_by_riot_id(
        self,
        game_name: str,
        tag_line: str,
        platform: str = "tw2",
    ) -> dict[str, Any]:
        """Resolve Riot ID (gameName#tagLine) to account info including puuid."""
        routing = self.resolve_routing(platform)
        encoded_name = quote(game_name, safe="")
        encoded_tag = quote(tag_line, safe="")
        url = (
            f"https://{routing.account_region}.api.riotgames.com"
            f"/riot/account/v1/accounts/by-riot-id/{encoded_name}/{encoded_tag}"
        )
        return await self._request(url)

    async def get_match_ids_by_puuid(
        self,
        puuid: str,
        count: int = 20,
        start: int = 0,
        platform: str = "tw2",
    ) -> list[str]:
        """Fetch a list of recent TFT match IDs for the given player puuid."""
        routing = self.resolve_routing(platform)
        url = (
            f"https://{routing.match_region}.api.riotgames.com"
            f"/tft/match/v1/matches/by-puuid/{puuid}/ids"
        )
        return await self._request(url, params={"start": start, "count": count})

    async def get_match(self, match_id: str, platform: str = "tw2") -> dict[str, Any]:
        """Fetch full match details for a single TFT match ID."""
        routing = self.resolve_routing(platform)
        url = (
            f"https://{routing.match_region}.api.riotgames.com"
            f"/tft/match/v1/matches/{match_id}"
        )
        return await self._request(url)

    async def get_league_entries(
        self,
        tier: str = "challenger",
        platform: str = "tw2",
        queue: str = "RANKED_TFT",
    ) -> list[dict[str, Any]]:
        """Fetch high-elo ladder entries (challenger / grandmaster / master) sorted by LP."""
        normalized_tier = tier.lower().strip()
        if normalized_tier not in ("challenger", "grandmaster", "master"):
            raise ValueError(
                f"Unsupported tier '{tier}'. Choose from: challenger, grandmaster, master"
            )
        # Validate platform exists in our mapping
        self.resolve_routing(platform)
        host = platform.lower().strip()
        url = f"https://{host}.api.riotgames.com/tft/league/v1/{normalized_tier}"
        data = await self._request(url, params={"queue": queue})
        entries: list[dict[str, Any]] = data.get("entries", [])
        entries.sort(key=lambda e: int(e.get("leaguePoints", 0)), reverse=True)
        return entries

    async def get_division_entries(
        self,
        tier: str = "DIAMOND",
        division: str = "I",
        platform: str = "tw2",
        page: int = 1,
        queue: str = "RANKED_TFT",
    ) -> list[dict[str, Any]]:
        """Fetch divisional ladder entries (e.g. DIAMOND I-IV) sorted by LP descending."""
        normalized_tier = tier.upper().strip()
        normalized_div = division.upper().strip()
        valid_tiers = ("DIAMOND", "EMERALD", "PLATINUM", "GOLD", "SILVER", "BRONZE", "IRON")
        if normalized_tier not in valid_tiers:
            raise ValueError(f"Unsupported divisional tier '{tier}'.")
        if normalized_div not in ("I", "II", "III", "IV"):
            raise ValueError(f"Unsupported division '{division}'. Choose I, II, III, or IV.")

        self.resolve_routing(platform)
        host = platform.lower().strip()
        url = (
            f"https://{host}.api.riotgames.com"
            f"/tft/league/v1/entries/{normalized_tier}/{normalized_div}"
        )
        entries: list[dict[str, Any]] = await self._request(
            url, params={"queue": queue, "page": page}
        )
        entries.sort(key=lambda e: int(e.get("leaguePoints", 0)), reverse=True)
        return entries

    async def get_all_division_entries(
        self,
        tier: str = "DIAMOND",
        division: str = "I",
        platform: str = "tw2",
        queue: str = "RANKED_TFT",
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        """Fetch all pages of a divisional ladder (e.g. all Diamond IV pages)."""
        all_entries: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            page_entries = await self.get_division_entries(
                tier=tier, division=division, platform=platform, page=page, queue=queue
            )
            if not page_entries:
                break
            all_entries.extend(page_entries)
            # Riot returns 205 entries per full page; fewer indicates the last page
            if len(page_entries) < 205:
                break
        all_entries.sort(key=lambda e: int(e.get("leaguePoints", 0)), reverse=True)
        return all_entries
