from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class TeamPlannerEntry:
    tft_set: str  # e.g. "TFTSet18", "TFTSet19"
    character_id: str  # e.g. "DA_Gromp18_AP"
    planner_code: int  # integer ID encoded as 3-digit lowercase hex in v2 team codes
    display_name: str


class CommunityDragonClient:
    """Async client for CommunityDragon's TFT Team Planner code mapping."""

    TEAM_PLANNER_URL = (
        "https://raw.communitydragon.org/latest/plugins/"
        "rcp-be-lol-game-data/global/default/v1/tftchampions-teamplanner.json"
    )

    def __init__(self, timeout: float = 20.0) -> None:
        self._client = httpx.AsyncClient(timeout=timeout)

    async def __aenter__(self) -> "CommunityDragonClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_team_planner_codes(self) -> tuple[list[str], list[TeamPlannerEntry]]:
        """Download tftchampions-teamplanner.json and parse all sets & champion codes."""
        resp = await self._client.get(self.TEAM_PLANNER_URL)
        resp.raise_for_status()
        data: dict[str, list[dict]] = resp.json()

        sets_found: list[str] = sorted(data.keys())
        entries: list[TeamPlannerEntry] = []

        for tft_set, champions in data.items():
            if not isinstance(champions, list):
                continue
            for champ in champions:
                cid = champ.get("character_id")
                code = champ.get("team_planner_code")
                if not cid or code is None:
                    continue
                entries.append(
                    TeamPlannerEntry(
                        tft_set=str(tft_set),
                        character_id=str(cid),
                        planner_code=int(code),
                        display_name=str(champ.get("display_name") or cid),
                    )
                )
        return sets_found, entries
