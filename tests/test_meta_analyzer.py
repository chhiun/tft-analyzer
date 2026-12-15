import time
from types import SimpleNamespace

from app.services.meta_analyzer import (
    analyze_meta_comps,
    analyze_special_items,
    bitmask_jaccard,
    classify_special_item,
    jaccard_similarity,
)


def _make_board(
    placement: int,
    unit_ids: list[str],
    items_by_unit: dict[str, list[str]] | None = None,
    trait_name: str = "DA_KDA19",
) -> SimpleNamespace:
    items_map = items_by_unit or {}
    return SimpleNamespace(
        placement=placement,
        gold_left=5,
        level=8,
        units=[
            {
                "character_id": uid,
                "tier": 2,
                "itemNames": items_map.get(uid, []),
            }
            for uid in unit_ids
        ],
        traits=[
            {
                "name": trait_name,
                "num_units": 5,
                "style": 3,
                "tier_current": 2,
            }
        ],
    )


def test_classify_special_item() -> None:
    assert classify_special_item("DA_Artifact_BlightingJewel") == "artifact"
    assert classify_special_item("TFT_Item_OrnnMuramana") == "artifact"
    assert classify_special_item("DA_KDA19_Emblem") == "emblem"
    assert classify_special_item("TFT_Item_InfinityEdge") is None


def test_jaccard_similarity() -> None:
    a = frozenset(["U1", "U2", "U3", "U4"])
    b = frozenset(["U1", "U2", "U5", "U6"])
    assert jaccard_similarity(a, b) == 2 / 6


def test_analyze_meta_comps_clusters_and_grades_tiers() -> None:
    comp_a_units = ["A1", "A2", "A3", "A4", "A5", "A6"]
    comp_b_units = ["B1", "B2", "B3", "B4", "B5", "B6"]

    boards = [
        *[
            _make_board(
                placement=2,
                unit_ids=comp_a_units,
                items_by_unit={"A1": ["ITEM_BLUE", "ITEM_JG"]},
                trait_name="TRAIT_A",
            )
            for _ in range(8)
        ],
        *[
            _make_board(
                placement=6,
                unit_ids=comp_b_units,
                items_by_unit={"B1": ["ITEM_IE"]},
                trait_name="TRAIT_B",
            )
            for _ in range(8)
        ],
    ]
    lookup = {
        ("champion", "A1"): ("阿璃", None),
        ("trait", "TRAIT_A"): ("K/DA", None),
        ("item", "ITEM_BLUE"): ("藍霸符", None),
    }

    tier_list, board_map, _ = analyze_meta_comps(
        boards, asset_lookup=lookup, tft_set_number=19, min_cluster_size=5
    )

    assert tier_list.tft_set_number == 19
    assert tier_list.boards_analyzed == 16
    assert len(tier_list.comps) == 2
    assert len(board_map) == 16

    best = tier_list.comps[0]
    assert best.tier == "S"
    assert best.name == "K/DA 阿璃"
    assert best.avg_placement == 2.0
    assert best.top4_rate == 1.0
    assert best.core_units[0].recommended_items[0].name == "藍霸符"


def test_analyze_special_items_computes_negative_delta_for_strong_combo() -> None:
    comp_units = ["A1", "A2", "A3", "A4", "A5", "A6"]
    # 6 baseline boards averaging placement 5.0 without artifact
    boards = [_make_board(placement=5, unit_ids=comp_units) for _ in range(6)]
    # 4 boards with Blighting Jewel on A1 averaging placement 1.5 -> strong negative delta!
    boards += [
        _make_board(
            placement=1 if i < 2 else 2,
            unit_ids=comp_units,
            items_by_unit={"A1": ["DA_Artifact_BlightingJewel"]},
        )
        for i in range(4)
    ]

    lookup = {
        ("champion", "A1"): ("阿璃", None),
        ("trait", "DA_KDA19"): ("K/DA", None),
        ("item", "DA_Artifact_BlightingJewel"): ("枯萎寶石", None),
    }

    res = analyze_special_items(
        boards,
        asset_lookup=lookup,
        tft_set_number=19,
        category="artifact",
        min_item_games=3,
        min_pair_games=2,
    )

    assert len(res.items) == 1
    jewel = res.items[0]
    assert jewel.item_name == "枯萎寶石"
    assert jewel.category == "artifact"
    assert jewel.avg_placement == 1.5
    assert jewel.best_holders[0].unit_name == "阿璃"
    # Baseline of A1 across all 10 games is (6*5 + 4*1.5)/10 = 3.6; with jewel = 1.5 -> delta = -2.1
    assert jewel.best_holders[0].delta < -1.5
    assert jewel.best_comps[0].delta < -1.5


def test_bitmask_jaccard_and_linear_clustering_speed() -> None:
    assert bitmask_jaccard(0b1111, 4, 0b00111100, 4) == 2 / 6

    # Generate 4,000 synthetic boards across 4 distinct comps and verify sub-second clustering
    comps = [
        [f"C{c}_U{u}" for u in range(7)]
        for c in range(4)
    ]
    boards = [
        _make_board(placement=(i % 8) + 1, unit_ids=comps[i % 4], trait_name=f"T{i % 4}")
        for i in range(4000)
    ]

    t0 = time.perf_counter()
    tier_list, board_map, _ = analyze_meta_comps(boards, min_cluster_size=20)
    elapsed = time.perf_counter() - t0

    assert len(tier_list.comps) == 4
    assert len(board_map) == 4000
    assert elapsed < 3.0


def test_niche_high_avg_comp_is_tagged_conditional_and_capped_below_s() -> None:
    # 5 comps across 500 boards:
    # - Comp 0 (staple): 140 games (28%), avg 4.15 -> should be S + meta_staple
    # - Comp 1 (niche high-cap like Xayah): 10 games (2%), avg 4.00 -> capped at A + conditional
    # - Comps 2-4 (mid/weak): 350 games total
    boards = []
    # Staple strong comp (140 games, avg 4.15)
    for i in range(140):
        pl = 1 if i % 5 == 0 else (3 if i % 2 == 0 else 6)
        boards.append(_make_board(pl, [f"S0_U{u}" for u in range(7)], trait_name="T_STAPLE"))
    # Niche conditional comp (10 games = 2% play rate, avg 4.00, 20% win)
    for i in range(10):
        pl = 1 if i < 2 else (4 if i < 7 else 6)
        boards.append(_make_board(pl, [f"N1_U{u}" for u in range(7)], trait_name="T_NICHE"))
    # 3 filler comps (avg ~4.6 - 5.2)
    for c_idx, avg_pl in ((2, 4), (3, 5), (4, 6)):
        for _ in range(110):
            boards.append(
                _make_board(avg_pl, [f"F{c_idx}_U{u}" for u in range(7)], trait_name=f"T_F{c_idx}")
            )

    tier_list, _, _ = analyze_meta_comps(boards, min_cluster_size=8)
    by_trait = {c.key_traits[0].id: c for c in tier_list.comps}

    assert by_trait["T_STAPLE"].tier == "S"
    assert by_trait["T_STAPLE"].archetype == "meta_staple"
    assert by_trait["T_NICHE"].archetype == "conditional"
    assert by_trait["T_NICHE"].tier != "S"
