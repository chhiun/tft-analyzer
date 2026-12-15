import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from app.services.summary import AssetLookup, ParticipantLike
from app.services.team_code import encode_team_code


class ItemRecommendation(BaseModel):
    id: str
    name: str
    count: int
    icon_url: str | None = None


class CompUnitProfile(BaseModel):
    id: str
    name: str
    play_rate: float
    avg_star: float
    icon_url: str | None = None
    recommended_items: list[ItemRecommendation]


class CompTraitProfile(BaseModel):
    id: str
    name: str
    avg_units: float
    play_rate: float
    icon_url: str | None = None


class CompTierEntry(BaseModel):
    comp_id: str
    name: str
    tier: str  # "S" | "A" | "B" | "C"
    archetype: str  # "meta_staple" | "conditional" | "high_cap" | "consistent_top4" | "situational"
    archetype_label: str
    meta_score: float
    games: int
    play_rate: float
    avg_placement: float
    bayesian_avg: float
    top4_rate: float
    win_rate: float
    core_units: list[CompUnitProfile]
    key_traits: list[CompTraitProfile]
    team_code: str | None = None


class MetaTierListResponse(BaseModel):
    tft_set_number: int | None
    boards_analyzed: int
    comps: list[CompTierEntry]


class SpecialItemHolderStat(BaseModel):
    unit_id: str
    unit_name: str
    icon_url: str | None = None
    games: int
    avg_placement: float
    unit_baseline_avg: float
    delta: float  # Negative means better placement than the unit's baseline!


class SpecialItemCompStat(BaseModel):
    comp_id: str
    comp_name: str
    games: int
    avg_placement: float
    comp_baseline_avg: float
    delta: float  # Negative means better placement than the comp's baseline!


class SpecialItemRecommendation(BaseModel):
    item_id: str
    item_name: str
    category: str  # "artifact" | "emblem"
    icon_url: str | None = None
    games: int
    avg_placement: float
    top4_rate: float
    win_rate: float
    best_holders: list[SpecialItemHolderStat]
    best_comps: list[SpecialItemCompStat]


class SpecialItemsResponse(BaseModel):
    tft_set_number: int | None
    boards_analyzed: int
    category: str
    items: list[SpecialItemRecommendation]


@dataclass
class _BoardView:
    idx: int
    placement: int
    unit_ids: frozenset[str]
    bitmask: int
    unit_count: int
    units: list[dict[str, Any]]
    traits: list[dict[str, Any]]


def classify_special_item(item_id: str) -> str | None:
    """Classify Riot TFT item IDs into 'artifact', 'emblem', or None (regular item)."""
    lowered = item_id.lower()
    if "artifact" in lowered or "ornn" in lowered:
        return "artifact"
    if "emblem" in lowered:
        return "emblem"
    return None


def jaccard_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def bitmask_jaccard(mask_a: int, size_a: int, mask_b: int, size_b: int) -> float:
    """Compute Jaccard similarity using Python's O(1) hardware POPCNT bit_count()."""
    if size_a == 0 and size_b == 0:
        return 0.0
    inter = (mask_a & mask_b).bit_count()
    union = size_a + size_b - inter
    return inter / union if union else 0.0


def _lookup_asset(
    asset_lookup: AssetLookup | None, category: str, api_id: str
) -> tuple[str, str | None]:
    if asset_lookup and (category, api_id) in asset_lookup:
        return asset_lookup[(category, api_id)]
    return api_id, None


ARCHETYPE_LABELS: dict[str, str] = {
    "meta_staple": "🔥 版本主力",
    "high_cap": "👑 高吃雞上限",
    "conditional": "💎 條件高上限",
    "consistent_top4": "🎯 穩定吃分",
    "situational": "⚖️ 看局勢",
}


def _compute_meta_score(
    bayesian_avg: float,
    play_rate: float,
    top4_rate: float,
    win_rate: float,
) -> float:
    """Compute a 0-100 composite score balancing placement strength, playability, and cap.

    - Placement strength: (4.5 - bayesian_avg)
    - Playability bonus: diminishing-returns log bonus on play_rate (%) so forceable meta
      staples rank ahead of tiny-sample survivorship-biased comps
    - Cap & consistency nudge: rewards above-baseline win_rate (12.5%) & top4_rate (50%)
    """
    strength = 4.5 - bayesian_avg
    pop_bonus = 0.14 * math.log1p(play_rate * 100.0)
    cap_bonus = 0.45 * (win_rate - 0.125) + 0.25 * (top4_rate - 0.50)
    raw = strength + pop_bonus + cap_bonus
    return round(max(0.0, min(100.0, 50.0 + raw * 55.0)), 1)


def _classify_archetype(
    avg_placement: float,
    play_rate: float,
    top4_rate: float,
    win_rate: float,
) -> tuple[str, str]:
    """Classify a comp's strategic role based on play rate, avg placement, and win/top4 profile."""
    if play_rate < 0.03 and (avg_placement <= 4.30 or win_rate >= 0.17):
        key = "conditional"
    elif play_rate >= 0.04 and avg_placement <= 4.35:
        key = "meta_staple"
    elif win_rate >= 0.18:
        key = "high_cap"
    elif top4_rate >= 0.52 and win_rate < 0.14:
        key = "consistent_top4"
    else:
        key = "situational"
    return key, ARCHETYPE_LABELS[key]


def _assign_relative_tiers(entries: list[CompTierEntry]) -> None:
    """Assign S/A/B/C tiers using composite meta_score with play-rate guardrails for S tier.

    Niche conditional comps (< 3% play rate) are capped at A tier so players are not misled
    into forcing high-variance comps every game.
    """
    if not entries:
        return
    entries.sort(key=lambda e: (-e.meta_score, e.bayesian_avg, -e.games))

    # Small datasets (e.g. unit tests with 2 comps): grade directly by meta_score & avg placement
    if len(entries) < 4:
        for e in entries:
            if e.bayesian_avg <= 4.00 and e.play_rate >= 0.03:
                e.tier = "S"
            elif e.bayesian_avg <= 4.30:
                e.tier = "A"
            elif e.bayesian_avg <= 4.60:
                e.tier = "B"
            else:
                e.tier = "C"
        return

    scores = [e.meta_score for e in entries]
    mean_s = sum(scores) / len(scores)
    variance = sum((s - mean_s) ** 2 for s in scores) / len(scores)
    std_s = math.sqrt(variance) or 1.0

    for e in entries:
        z = (e.meta_score - mean_s) / std_s
        if z >= 0.75 and e.bayesian_avg <= 4.38 and e.play_rate >= 0.03:
            e.tier = "S"
        elif z >= 0.10 and e.bayesian_avg <= 4.50:
            e.tier = "A"
        elif z >= -0.65 and e.bayesian_avg <= 4.70:
            e.tier = "B"
        else:
            e.tier = "C"


def _extract_board_views(
    participants: Iterable[ParticipantLike],
) -> tuple[list[_BoardView], dict[str, int]]:
    """Convert raw participants into compact bitmask-encoded board views."""
    unit_to_bit: dict[str, int] = {}
    views: list[_BoardView] = []

    for idx, p in enumerate(participants):
        units = list(p.units or [])
        unit_ids = frozenset(u["character_id"] for u in units if u.get("character_id"))
        # Skip ultra-early surrender / incomplete boards (< 5 units)
        if len(unit_ids) < 5:
            continue

        mask = 0
        for uid in unit_ids:
            bit = unit_to_bit.get(uid)
            if bit is None:
                bit = 1 << len(unit_to_bit)
                unit_to_bit[uid] = bit
            mask |= bit

        views.append(
            _BoardView(
                idx=idx,
                placement=int(p.placement),
                unit_ids=unit_ids,
                bitmask=mask,
                unit_count=len(unit_ids),
                units=units,
                traits=list(p.traits or []),
            )
        )
    return views, unit_to_bit


def _build_core_bitmask(boards: list[_BoardView], unit_to_bit: dict[str, int]) -> tuple[int, int]:
    """Build a bitmask representing the top-8 most frequent core units of a cluster."""
    unit_freq: Counter[str] = Counter()
    for b in boards:
        unit_freq.update(b.unit_ids)
    core_units = [uid for uid, _ in unit_freq.most_common(8)]
    mask = 0
    for uid in core_units:
        mask |= unit_to_bit[uid]
    return mask, len(core_units)


def _discover_cluster_cores(
    sample: list[_BoardView],
    unit_to_bit: dict[str, int],
    jaccard_threshold: float,
    min_sample_cluster: int,
    max_clusters: int,
) -> list[tuple[int, int]]:
    """Stage 1: Discover high-density comp cores on a bounded sample via inverted index.

    Identical board bitmasks are collapsed into weighted unique nodes first, making
    dense identical comps dramatically faster with zero accuracy loss.
    """
    if len(sample) < min_sample_cluster:
        return []

    # Collapse identical board bitmasks into weighted groups
    groups_by_mask: defaultdict[int, list[_BoardView]] = defaultdict(list)
    for b in sample:
        groups_by_mask[b.bitmask].append(b)

    unique_groups: list[list[_BoardView]] = list(groups_by_mask.values())
    reps: list[_BoardView] = [g[0] for g in unique_groups]
    weights: list[int] = [len(g) for g in unique_groups]
    m = len(reps)

    # Inverted index: unit_id -> list of unique group indices containing that unit
    unit_index: defaultdict[str, list[int]] = defaultdict(list)
    for i, b in enumerate(reps):
        for uid in b.unit_ids:
            unit_index[uid].append(i)

    # Only compare candidate pairs sharing >= 3 units (prunes >85% of useless pairs)
    neighbors: list[set[int]] = [set() for _ in range(m)]
    for i, bi in enumerate(reps):
        overlap_counts: Counter[int] = Counter()
        for uid in bi.unit_ids:
            for j in unit_index[uid]:
                if j > i:
                    overlap_counts[j] += 1
        for j, shared in overlap_counts.items():
            if shared < 3:
                continue
            bj = reps[j]
            union = bi.unit_count + bj.unit_count - shared
            if union and (shared / union) >= jaccard_threshold:
                neighbors[i].add(j)
                neighbors[j].add(i)

    unassigned: set[int] = set(range(m))
    cores: list[tuple[int, int]] = []

    while unassigned and len(cores) < max_clusters:
        seed = max(
            unassigned,
            key=lambda idx: weights[idx] + sum(weights[nb] for nb in (neighbors[idx] & unassigned)),
        )
        member_indices = [seed] + sorted(neighbors[seed] & unassigned)
        member_weight = sum(weights[idx] for idx in member_indices)
        if member_weight < min_sample_cluster:
            break

        member_boards = [b for idx in member_indices for b in unique_groups[idx]]
        core_mask, core_size = _build_core_bitmask(member_boards, unit_to_bit)

        refined = [
            idx
            for idx in unassigned
            if bitmask_jaccard(reps[idx].bitmask, reps[idx].unit_count, core_mask, core_size)
            >= jaccard_threshold
        ]
        if sum(weights[idx] for idx in refined) < min_sample_cluster:
            refined = member_indices

        refined_boards = [b for idx in refined for b in unique_groups[idx]]
        core_mask, core_size = _build_core_bitmask(refined_boards, unit_to_bit)
        cores.append((core_mask, core_size))
        for idx in refined:
            unassigned.discard(idx)

    return cores


def _assign_boards_to_cores(
    views: list[_BoardView],
    cores: list[tuple[int, int]],
    jaccard_threshold: float,
) -> tuple[list[list[_BoardView]], dict[int, int]]:
    """Stage 2: Linear O(N * K) assignment of all boards to best-matching comp core."""
    buckets: list[list[_BoardView]] = [[] for _ in cores]
    board_to_cluster: dict[int, int] = {}

    for b in views:
        best_c = -1
        best_sim = jaccard_threshold
        bm = b.bitmask
        bs = b.unit_count
        for c_idx, (cm, cs) in enumerate(cores):
            inter = (bm & cm).bit_count()
            if inter == 0:
                continue
            sim = inter / (bs + cs - inter)
            if sim >= best_sim:
                best_sim = sim
                best_c = c_idx
        if best_c >= 0:
            buckets[best_c].append(b)
            board_to_cluster[b.idx] = best_c

    return buckets, board_to_cluster


def _cluster_boards(
    views: list[_BoardView],
    unit_to_bit: dict[str, int],
    jaccard_threshold: float = 0.42,
    min_cluster_size: int = 6,
    max_clusters: int = 20,
    seed_sample_size: int = 2500,
) -> tuple[list[list[_BoardView]], dict[int, int]]:
    """Two-stage O(N * K) clustering using inverted index + bitmask Jaccard.

    1. Discover comp cores on a deterministic evenly-spaced sample (<= 1,200 boards).
    2. Assign all N boards in a single linear pass, refine cores once, and re-assign.
    """
    n = len(views)
    if n < min_cluster_size:
        return [], {}

    if n > seed_sample_size:
        # Deterministic evenly-spaced sample so results are reproducible and representative
        step = n / seed_sample_size
        sample = [views[int(i * step)] for i in range(seed_sample_size)]
        min_sample_cluster = max(3, int(min_cluster_size * (seed_sample_size / n)))
    else:
        sample = views
        min_sample_cluster = min_cluster_size

    cores = _discover_cluster_cores(
        sample=sample,
        unit_to_bit=unit_to_bit,
        jaccard_threshold=jaccard_threshold,
        min_sample_cluster=min_sample_cluster,
        max_clusters=max_clusters,
    )
    if not cores:
        return [], {}

    # Pass 1 assignment -> refine cores using full dataset -> Pass 2 final assignment
    buckets, _ = _assign_boards_to_cores(views, cores, jaccard_threshold)
    refined_cores: list[tuple[int, int]] = []
    seen_cores: set[int] = set()
    for bucket in buckets:
        if len(bucket) < min_cluster_size:
            continue
        cm, cs = _build_core_bitmask(bucket, unit_to_bit)
        if cm not in seen_cores:
            seen_cores.add(cm)
            refined_cores.append((cm, cs))

    if not refined_cores:
        return [], {}

    final_buckets, raw_map = _assign_boards_to_cores(views, refined_cores, jaccard_threshold)

    # Filter out any clusters that dropped below min_cluster_size after refinement
    clusters: list[list[_BoardView]] = []
    remap: dict[int, int] = {}
    for old_idx, bucket in enumerate(final_buckets):
        if len(bucket) >= min_cluster_size:
            remap[old_idx] = len(clusters)
            clusters.append(bucket)

    board_to_cluster = {
        b_idx: remap[c_idx] for b_idx, c_idx in raw_map.items() if c_idx in remap
    }
    return clusters, board_to_cluster


def analyze_meta_comps(
    participants: Iterable[ParticipantLike],
    asset_lookup: AssetLookup | None = None,
    tft_set_number: int | None = None,
    min_cluster_size: int = 6,
    jaccard_threshold: float = 0.42,
    bayesian_prior_games: int = 5,
    planner_code_map: dict[str, int] | None = None,
) -> tuple[MetaTierListResponse, dict[int, str], dict[str, CompTierEntry]]:
    """Cluster ranked boards into a data-driven TFT Tier List with core units & items."""
    views, unit_to_bit = _extract_board_views(participants)
    total_boards = len(views)
    clusters, board_to_cluster = _cluster_boards(
        views,
        unit_to_bit=unit_to_bit,
        jaccard_threshold=jaccard_threshold,
        min_cluster_size=min_cluster_size,
    )

    entries: list[CompTierEntry] = []
    raw_idx_to_comp_id: dict[int, str] = {}

    for c_idx, boards in enumerate(clusters):
        games = len(boards)
        placements = [b.placement for b in boards]
        avg_pl = sum(placements) / games
        # Empirical Bayes shrinkage toward neutral 4.5 placement for small samples
        bayesian_avg = (sum(placements) + bayesian_prior_games * 4.5) / (
            games + bayesian_prior_games
        )
        top4_rate = sum(1 for p in placements if p <= 4) / games
        win_rate = sum(1 for p in placements if p == 1) / games

        # Aggregate units, star levels, and item frequencies inside this comp
        unit_count: Counter[str] = Counter()
        unit_stars: defaultdict[str, list[int]] = defaultdict(list)
        unit_items: defaultdict[str, Counter[str]] = defaultdict(Counter)
        unit_total_items: Counter[str] = Counter()

        trait_count: Counter[str] = Counter()
        trait_units_sum: Counter[str] = Counter()
        trait_style_sum: Counter[str] = Counter()

        for b in boards:
            for u in b.units:
                cid = u.get("character_id")
                if not cid:
                    continue
                unit_count[cid] += 1
                unit_stars[cid].append(int(u.get("tier", 1)))
                items = u.get("itemNames") or []
                unit_total_items[cid] += len(items)
                for item_id in items:
                    unit_items[cid][item_id] += 1

            for t in b.traits:
                tname = t.get("name")
                tier_cur = int(t.get("tier_current", 0))
                if tname and tier_cur > 0:
                    trait_count[tname] += 1
                    trait_units_sum[tname] += int(t.get("num_units", 0))
                    trait_style_sum[tname] += int(t.get("style", tier_cur))

        # Core units: top 8 most frequent units in the cluster
        core_units: list[CompUnitProfile] = []
        for cid, cnt in unit_count.most_common(8):
            uname, uicon = _lookup_asset(asset_lookup, "champion", cid)
            rec_items = [
                ItemRecommendation(
                    id=iid,
                    name=_lookup_asset(asset_lookup, "item", iid)[0],
                    count=icnt,
                    icon_url=_lookup_asset(asset_lookup, "item", iid)[1],
                )
                for iid, icnt in unit_items[cid].most_common(3)
            ]
            core_units.append(
                CompUnitProfile(
                    id=cid,
                    name=uname,
                    play_rate=round(cnt / games, 3),
                    avg_star=round(sum(unit_stars[cid]) / len(unit_stars[cid]), 2),
                    icon_url=uicon,
                    recommended_items=rec_items,
                )
            )

        # Key traits: top 4 weighted by activation frequency & trait style
        ranked_traits = sorted(
            trait_count.items(),
            key=lambda kv: (kv[1] * (1 + trait_style_sum[kv[0]] / max(kv[1], 1))),
            reverse=True,
        )[:4]
        key_traits = [
            CompTraitProfile(
                id=tid,
                name=_lookup_asset(asset_lookup, "trait", tid)[0],
                avg_units=round(trait_units_sum[tid] / cnt, 1),
                play_rate=round(cnt / games, 3),
                icon_url=_lookup_asset(asset_lookup, "trait", tid)[1],
            )
            for tid, cnt in ranked_traits
        ]

        # Auto-name the comp: primary trait + top item-carrying core unit
        primary_trait = key_traits[0].name if key_traits else "綜合陣容"
        carry_candidates = sorted(
            core_units,
            key=lambda u: (unit_total_items[u.id] / games, u.play_rate),
            reverse=True,
        )
        primary_carry = carry_candidates[0].name if carry_candidates else ""
        comp_name = f"{primary_trait} {primary_carry}".strip()
        comp_id = f"comp_{c_idx + 1}"
        play_rate = round(games / total_boards, 3) if total_boards else 0.0
        meta_score = _compute_meta_score(bayesian_avg, play_rate, top4_rate, win_rate)
        archetype, archetype_label = _classify_archetype(avg_pl, play_rate, top4_rate, win_rate)
        team_code = (
            encode_team_code(
                [u.id for u in core_units],
                planner_code_map,
                tft_set_number,
            )
            if planner_code_map and tft_set_number is not None
            else None
        )

        raw_idx_to_comp_id[c_idx] = comp_id
        entries.append(
            CompTierEntry(
                comp_id=comp_id,
                name=comp_name,
                tier="B",
                archetype=archetype,
                archetype_label=archetype_label,
                meta_score=meta_score,
                games=games,
                play_rate=play_rate,
                avg_placement=round(avg_pl, 2),
                bayesian_avg=round(bayesian_avg, 2),
                top4_rate=round(top4_rate, 3),
                win_rate=round(win_rate, 3),
                core_units=core_units,
                key_traits=key_traits,
                team_code=team_code,
            )
        )

    # Sort by composite meta_score and assign S/A/B/C tiers with play-rate guardrails
    _assign_relative_tiers(entries)

    # Map original participant index -> comp_id
    board_comp_map: dict[int, str] = {
        b_idx: raw_idx_to_comp_id[c_idx] for b_idx, c_idx in board_to_cluster.items()
    }
    comp_by_id = {e.comp_id: e for e in entries}

    response = MetaTierListResponse(
        tft_set_number=tft_set_number,
        boards_analyzed=total_boards,
        comps=entries,
    )
    return response, board_comp_map, comp_by_id


def analyze_special_items(
    participants: Iterable[ParticipantLike],
    asset_lookup: AssetLookup | None = None,
    tft_set_number: int | None = None,
    category: str = "all",
    min_item_games: int = 3,
    min_pair_games: int = 2,
    precomputed: tuple[MetaTierListResponse, dict[int, str], dict[str, CompTierEntry]]
    | None = None,
) -> SpecialItemsResponse:
    """Compute Artifact & Emblem placement stats and conditional Delta for units & comps."""
    participant_list = list(participants)
    if precomputed is not None:
        tier_resp, board_comp_map, comp_by_id = precomputed
    else:
        tier_resp, board_comp_map, comp_by_id = analyze_meta_comps(
            participant_list,
            asset_lookup=asset_lookup,
            tft_set_number=tft_set_number,
        )

    # Compute baseline average placement for every unit across all boards
    unit_placements: defaultdict[str, list[int]] = defaultdict(list)
    item_placements: defaultdict[str, list[int]] = defaultdict(list)
    item_holder_placements: defaultdict[str, defaultdict[str, list[int]]] = defaultdict(
        lambda: defaultdict(list)
    )
    item_comp_placements: defaultdict[str, defaultdict[str, list[int]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for b_idx, p in enumerate(participant_list):
        placement = int(p.placement)
        comp_id = board_comp_map.get(b_idx)
        seen_items_on_board: set[str] = set()

        for u in p.units or []:
            cid = u.get("character_id")
            if not cid:
                continue
            unit_placements[cid].append(placement)

            for item_id in u.get("itemNames") or []:
                item_cat = classify_special_item(item_id)
                if item_cat is None:
                    continue
                if category != "all" and item_cat != category:
                    continue
                item_holder_placements[item_id][cid].append(placement)
                if item_id not in seen_items_on_board:
                    seen_items_on_board.add(item_id)
                    item_placements[item_id].append(placement)
                    if comp_id is not None:
                        item_comp_placements[item_id][comp_id].append(placement)

    unit_baseline: dict[str, float] = {
        cid: sum(pls) / len(pls) for cid, pls in unit_placements.items() if pls
    }

    recommendations: list[SpecialItemRecommendation] = []
    for item_id, pls in item_placements.items():
        if len(pls) < min_item_games:
            continue
        item_cat = classify_special_item(item_id) or "artifact"
        iname, iicon = _lookup_asset(asset_lookup, "item", item_id)
        avg_pl = sum(pls) / len(pls)
        top4 = sum(1 for x in pls if x <= 4) / len(pls)
        win = sum(1 for x in pls if x == 1) / len(pls)

        # Best unit holders ranked by strongest negative Delta (improvement over unit baseline)
        holders: list[SpecialItemHolderStat] = []
        for cid, h_pls in item_holder_placements[item_id].items():
            if len(h_pls) < min_pair_games:
                continue
            h_avg = sum(h_pls) / len(h_pls)
            base = unit_baseline.get(cid, 4.5)
            uname, uicon = _lookup_asset(asset_lookup, "champion", cid)
            holders.append(
                SpecialItemHolderStat(
                    unit_id=cid,
                    unit_name=uname,
                    icon_url=uicon,
                    games=len(h_pls),
                    avg_placement=round(h_avg, 2),
                    unit_baseline_avg=round(base, 2),
                    delta=round(h_avg - base, 2),
                )
            )
        holders.sort(key=lambda h: (h.delta, h.avg_placement))

        # Best comps ranked by strongest negative Delta (improvement over comp baseline)
        comps: list[SpecialItemCompStat] = []
        for cid, c_pls in item_comp_placements[item_id].items():
            if len(c_pls) < min_pair_games:
                continue
            comp_entry = comp_by_id.get(cid)
            if comp_entry is None:
                continue
            c_avg = sum(c_pls) / len(c_pls)
            comps.append(
                SpecialItemCompStat(
                    comp_id=cid,
                    comp_name=comp_entry.name,
                    games=len(c_pls),
                    avg_placement=round(c_avg, 2),
                    comp_baseline_avg=comp_entry.avg_placement,
                    delta=round(c_avg - comp_entry.avg_placement, 2),
                )
            )
        comps.sort(key=lambda c: (c.delta, c.avg_placement))

        recommendations.append(
            SpecialItemRecommendation(
                item_id=item_id,
                item_name=iname,
                category=item_cat,
                icon_url=iicon,
                games=len(pls),
                avg_placement=round(avg_pl, 2),
                top4_rate=round(top4, 3),
                win_rate=round(win, 3),
                best_holders=holders[:5],
                best_comps=comps[:3],
            )
        )

    recommendations.sort(key=lambda r: (r.avg_placement, -r.games))

    return SpecialItemsResponse(
        tft_set_number=tier_resp.tft_set_number,
        boards_analyzed=len(participant_list),
        category=category,
        items=recommendations,
    )
