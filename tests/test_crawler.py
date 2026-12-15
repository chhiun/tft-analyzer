from app.db.repository import extract_patch_from_version, extract_platform_from_match_id
from app.services.crawler import deduplicate_match_ids, expand_tier_targets, infer_elo_bucket


def test_patch_and_platform_extraction() -> None:
    assert extract_patch_from_version("Linux Version 16.24.725.1234 <Releases/16.24>") == "16.24"
    assert extract_patch_from_version("TFT Unreal Version ?.?.?.?", fallback_patch="16.24.1") == (
        "16.24"
    )
    assert extract_platform_from_match_id("TW2_471747628") == "tw2"
    assert extract_platform_from_match_id("NA1_500001") == "na1"
    assert infer_elo_bucket(["challenger", "master"]) == "master_plus"
    assert infer_elo_bucket(["diamond"]) == "diamond"
    assert infer_elo_bucket(["emerald"]) == "emerald"


def test_expand_tier_targets() -> None:
    assert expand_tier_targets(["challenger", "diamond"]) == [
        ("challenger", None),
        ("diamond", "I"),
        ("diamond", "II"),
        ("diamond", "III"),
        ("diamond", "IV"),
    ]
    assert expand_tier_targets(["diamond_i", "diamond_ii"]) == [
        ("diamond", "I"),
        ("diamond", "II"),
    ]


def test_deduplicate_match_ids_removes_cross_player_lobby_overlaps() -> None:
    per_player = [
        ["TW2_100", "TW2_101", "TW2_102"],
        ["TW2_101", "TW2_103", "TW2_100"],  # Overlaps with player 1's lobby
        ["TW2_104", "TW2_103"],
    ]
    result = deduplicate_match_ids(per_player)
    assert result == ["TW2_100", "TW2_101", "TW2_102", "TW2_103", "TW2_104"]


def test_deduplicate_match_ids_handles_empty() -> None:
    assert deduplicate_match_ids([]) == []
    assert deduplicate_match_ids([[], []]) == []
