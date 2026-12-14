from types import SimpleNamespace

from app.services.summary import build_player_summary_from_participants


def test_build_player_summary_from_participants_db_rows() -> None:
    fake_rows = [
        SimpleNamespace(
            placement=2,
            gold_left=8,
            level=9,
            units=[{"character_id": "DA_Zac19"}, {"character_id": "DA_Pyke19"}],
            traits=[{"name": "DA_Juggernaut19", "tier_current": 2}],
        ),
        SimpleNamespace(
            placement=1,
            gold_left=16,
            level=9,
            units=[{"character_id": "DA_Zac19"}],
            traits=[
                {"name": "DA_Juggernaut19", "tier_current": 3},
                {"name": "DA_Inactive", "tier_current": 0},
            ],
        ),
    ]

    summary = build_player_summary_from_participants(fake_rows)

    assert summary.games_analyzed == 2
    assert summary.avg_placement == 1.5
    assert summary.top4_rate == 1.0
    assert summary.win_rate == 0.5
    assert summary.avg_gold_left == 12.0
    assert summary.avg_level == 9.0
    assert summary.top_units[0].name == "DA_Zac19"
    assert summary.top_units[0].count == 2
    assert len(summary.top_active_traits) == 1
    assert summary.top_active_traits[0].name == "DA_Juggernaut19"


def test_build_player_summary_resolves_localized_names_with_fallback() -> None:
    fake_rows = [
        SimpleNamespace(
            placement=1,
            gold_left=10,
            level=9,
            units=[{"character_id": "DA_KSante19"}, {"character_id": "UNKNOWN_UNIT"}],
            traits=[{"name": "DA_Juggernaut19", "tier_current": 2}],
        )
    ]
    lookup = {
        ("champion", "DA_KSante19"): ("卡桑帝", "https://example.com/ksante.png"),
        ("trait", "DA_Juggernaut19"): ("重裝戰士", "https://example.com/juggernaut.png"),
    }

    summary = build_player_summary_from_participants(fake_rows, asset_lookup=lookup)

    units_by_id = {u.id: u for u in summary.top_units}
    assert units_by_id["DA_KSante19"].name == "卡桑帝"
    assert units_by_id["DA_KSante19"].icon_url == "https://example.com/ksante.png"
    # Unknown ID should gracefully fall back to its raw api_id
    assert units_by_id["UNKNOWN_UNIT"].name == "UNKNOWN_UNIT"
    assert units_by_id["UNKNOWN_UNIT"].icon_url is None
    assert summary.top_active_traits[0].name == "重裝戰士"
