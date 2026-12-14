from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from pydantic import BaseModel

AssetLookup = Mapping[tuple[str, str], tuple[str, str | None]]


class NamedCount(BaseModel):
    id: str
    name: str
    count: int
    icon_url: str | None = None


class PlayerSummary(BaseModel):
    games_analyzed: int
    avg_placement: float
    top4_rate: float
    win_rate: float
    avg_gold_left: float
    avg_level: float
    top_units: list[NamedCount]
    top_active_traits: list[NamedCount]


class ParticipantLike(Protocol):
    placement: int
    gold_left: int
    level: int
    units: list[dict[str, Any]]
    traits: list[dict[str, Any]]


def _resolve_named_counts(
    counter: Counter[str],
    category: str,
    asset_lookup: AssetLookup | None,
    top_n: int = 5,
) -> list[NamedCount]:
    items: list[NamedCount] = []
    for api_id, count in counter.most_common(top_n):
        display_name = api_id
        icon_url = None
        if asset_lookup and (category, api_id) in asset_lookup:
            display_name, icon_url = asset_lookup[(category, api_id)]
        items.append(NamedCount(id=api_id, name=display_name, count=count, icon_url=icon_url))
    return items


def _aggregate_participants(
    records: Iterable[dict[str, Any]],
    asset_lookup: AssetLookup | None = None,
) -> PlayerSummary:
    placements: list[int] = []
    gold_left_list: list[int] = []
    levels: list[int] = []
    unit_counter: Counter[str] = Counter()
    trait_counter: Counter[str] = Counter()

    for rec in records:
        placements.append(int(rec.get("placement", 8)))
        gold_left_list.append(int(rec.get("gold_left", 0)))
        levels.append(int(rec.get("level", 1)))

        for unit in rec.get("units", []):
            character_id = unit.get("character_id")
            if character_id:
                unit_counter[character_id] += 1

        for trait in rec.get("traits", []):
            # tier_current > 0 means the trait breakpoint was actually activated
            if int(trait.get("tier_current", 0)) > 0 and trait.get("name"):
                trait_counter[trait["name"]] += 1

    total = len(placements)
    if total == 0:
        return PlayerSummary(
            games_analyzed=0,
            avg_placement=0.0,
            top4_rate=0.0,
            win_rate=0.0,
            avg_gold_left=0.0,
            avg_level=0.0,
            top_units=[],
            top_active_traits=[],
        )

    top4_count = sum(1 for p in placements if p <= 4)
    win_count = sum(1 for p in placements if p == 1)

    return PlayerSummary(
        games_analyzed=total,
        avg_placement=round(sum(placements) / total, 2),
        top4_rate=round(top4_count / total, 3),
        win_rate=round(win_count / total, 3),
        avg_gold_left=round(sum(gold_left_list) / total, 1),
        avg_level=round(sum(levels) / total, 2),
        top_units=_resolve_named_counts(unit_counter, "champion", asset_lookup),
        top_active_traits=_resolve_named_counts(trait_counter, "trait", asset_lookup),
    )


def build_player_summary(
    puuid: str,
    matches: list[dict[str, Any]],
    asset_lookup: AssetLookup | None = None,
) -> PlayerSummary:
    """Aggregate personal TFT statistics from raw Riot tft-match-v1 payloads."""
    player_records: list[dict[str, Any]] = []
    for match in matches:
        participants = match.get("info", {}).get("participants", [])
        me = next((p for p in participants if p.get("puuid") == puuid), None)
        if me is not None:
            player_records.append(me)
    return _aggregate_participants(player_records, asset_lookup=asset_lookup)


def build_player_summary_from_participants(
    participants: Iterable[ParticipantLike],
    asset_lookup: AssetLookup | None = None,
) -> PlayerSummary:
    """Aggregate personal TFT statistics directly from database Participant rows."""
    records = [
        {
            "placement": p.placement,
            "gold_left": p.gold_left,
            "level": p.level,
            "units": p.units,
            "traits": p.traits,
        }
        for p in participants
    ]
    return _aggregate_participants(records, asset_lookup=asset_lookup)
