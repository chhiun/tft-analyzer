from app.services.summary import build_player_summary


def test_build_player_summary_aggregates_metrics() -> None:
    puuid = "test-puuid-123"
    sample_matches = [
        {
            "info": {
                "participants": [
                    {
                        "puuid": puuid,
                        "placement": 1,
                        "gold_left": 12,
                        "level": 9,
                        "units": [
                            {"character_id": "TFT13_Jinx"},
                            {"character_id": "TFT13_Vi"},
                        ],
                        "traits": [
                            {"name": "TFT13_Rebel", "tier_current": 3},
                            {"name": "TFT13_Inactive", "tier_current": 0},
                        ],
                    }
                ]
            }
        },
        {
            "info": {
                "participants": [
                    {
                        "puuid": puuid,
                        "placement": 6,
                        "gold_left": 2,
                        "level": 8,
                        "units": [
                            {"character_id": "TFT13_Jinx"},
                        ],
                        "traits": [
                            {"name": "TFT13_Rebel", "tier_current": 1},
                        ],
                    }
                ]
            }
        },
    ]

    summary = build_player_summary(puuid, sample_matches)

    assert summary.games_analyzed == 2
    assert summary.avg_placement == 3.5
    assert summary.top4_rate == 0.5
    assert summary.win_rate == 0.5
    assert summary.avg_gold_left == 7.0
    assert summary.avg_level == 8.5
    assert summary.top_units[0].name == "TFT13_Jinx"
    assert summary.top_units[0].count == 2
    assert len(summary.top_active_traits) == 1
    assert summary.top_active_traits[0].name == "TFT13_Rebel"


def test_build_player_summary_empty_matches() -> None:
    summary = build_player_summary("missing-puuid", [])
    assert summary.games_analyzed == 0
    assert summary.avg_placement == 0.0
    assert summary.top_units == []
