from collections.abc import Mapping, Sequence

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.cdragon import CommunityDragonClient
from app.db.repository import upsert_team_planner_codes
from app.services.summary import AssetLookup

TEAM_CODE_VERSION = "02"
TEAM_CODE_SLOTS = 10
HEX_DIGITS_PER_SLOT = 3
EMPTY_SLOT_HEX = "000"


class TeamPlannerSyncResult(BaseModel):
    sets_available: list[str]
    total_champions: int


class DecodedChampion(BaseModel):
    character_id: str
    name: str
    planner_code: int
    icon_url: str | None = None


class DecodedTeamCode(BaseModel):
    version: str
    tft_set: str
    champions: list[DecodedChampion]
    unknown_codes: list[int]


def format_set_id(tft_set: int | str) -> str:
    """Normalize set identifier (e.g. 19 -> 'TFTSet19', 'TFTSet18' -> 'TFTSet18')."""
    if isinstance(tft_set, int):
        return f"TFTSet{tft_set}"
    cleaned = tft_set.strip()
    if cleaned.isdigit():
        return f"TFTSet{cleaned}"
    return cleaned


def encode_team_code(
    character_ids: Sequence[str],
    code_by_character: Mapping[str, int],
    tft_set: int | str,
    strict: bool = False,
) -> str | None:
    """Encode up to 10 TFT champion IDs into an in-game v2 Team Planner Code.

    Format: '02' + (10 slots x 3 lowercase hex digits, '000' for empty) + 'TFTSetXX'
    Returns None if no valid champions could be encoded (e.g., set mapping not yet published).
    """
    set_suffix = format_set_id(tft_set)
    slots: list[str] = []

    for cid in character_ids:
        if len(slots) >= TEAM_CODE_SLOTS:
            break
        code = code_by_character.get(cid)
        if code is None:
            if strict:
                raise ValueError(f"Unknown champion '{cid}' for {set_suffix}.")
            continue
        if not (1 <= code <= 0xFFF):
            raise ValueError(f"Team planner code {code} out of 12-bit range (1..4095).")
        slots.append(f"{code:0{HEX_DIGITS_PER_SLOT}x}")

    if not slots:
        return None

    while len(slots) < TEAM_CODE_SLOTS:
        slots.append(EMPTY_SLOT_HEX)

    return f"{TEAM_CODE_VERSION}{''.join(slots)}{set_suffix}"


def decode_team_code(
    team_code: str,
    code_by_character: Mapping[str, int],
    asset_lookup: AssetLookup | None = None,
) -> DecodedTeamCode:
    """Decode an in-game v2 Team Planner Code back into champion IDs & localized names."""
    cleaned = team_code.strip()
    min_len = len(TEAM_CODE_VERSION) + TEAM_CODE_SLOTS * HEX_DIGITS_PER_SLOT + len("TFTSet1")
    if len(cleaned) < min_len or not cleaned.startswith(TEAM_CODE_VERSION):
        raise ValueError("Invalid v2 Team Planner Code: must start with '02' and have 10 slots.")

    slots_end = len(TEAM_CODE_VERSION) + TEAM_CODE_SLOTS * HEX_DIGITS_PER_SLOT
    hex_body = cleaned[len(TEAM_CODE_VERSION) : slots_end]
    set_suffix = cleaned[slots_end:]

    if not set_suffix.startswith("TFTSet"):
        raise ValueError(f"Invalid set suffix '{set_suffix}': expected 'TFTSetXX'.")

    character_by_code = {int(code): cid for cid, code in code_by_character.items()}
    champions: list[DecodedChampion] = []
    unknown_codes: list[int] = []

    for i in range(0, len(hex_body), HEX_DIGITS_PER_SLOT):
        chunk = hex_body[i : i + HEX_DIGITS_PER_SLOT]
        try:
            code_val = int(chunk, 16)
        except ValueError as exc:
            raise ValueError(f"Invalid hex slot '{chunk}' in Team Planner Code.") from exc
        if code_val == 0:
            continue

        cid = character_by_code.get(code_val)
        if cid is None:
            unknown_codes.append(code_val)
            continue

        display_name = cid
        icon_url = None
        if asset_lookup and ("champion", cid) in asset_lookup:
            display_name, icon_url = asset_lookup[("champion", cid)]
        champions.append(
            DecodedChampion(
                character_id=cid,
                name=display_name,
                planner_code=code_val,
                icon_url=icon_url,
            )
        )

    return DecodedTeamCode(
        version=TEAM_CODE_VERSION,
        tft_set=set_suffix,
        champions=champions,
        unknown_codes=unknown_codes,
    )


async def sync_team_planner_codes(
    session: AsyncSession,
    client: CommunityDragonClient,
) -> TeamPlannerSyncResult:
    """Download CommunityDragon Team Planner mappings and upsert them into PostgreSQL."""
    sets_available, entries = await client.fetch_team_planner_codes()
    await upsert_team_planner_codes(session, entries)
    await session.commit()
    return TeamPlannerSyncResult(
        sets_available=sets_available,
        total_champions=len(entries),
    )
