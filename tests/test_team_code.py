import pytest

from app.services.team_code import decode_team_code, encode_team_code, format_set_id


def test_format_set_id() -> None:
    assert format_set_id(19) == "TFTSet19"
    assert format_set_id("18") == "TFTSet18"
    assert format_set_id("TFTSet18") == "TFTSet18"


def test_encode_and_decode_v2_team_code_roundtrip() -> None:
    mapping = {
        "DA_Gromp18_AP": 1026,  # 0x402
        "DA_Ahri18": 1015,  # 0x3f7
        "DA_Jax18": 1065,  # 0x429
    }
    asset_lookup = {
        ("champion", "DA_Ahri18"): ("阿璃", "https://example.com/ahri.png"),
        ("champion", "DA_Jax18"): ("賈克斯", None),
    }

    code = encode_team_code(
        ["DA_Ahri18", "DA_Jax18", "DA_Gromp18_AP"],
        mapping,
        tft_set=18,
    )
    assert code == "023f7429402000000000000000000000TFTSet18"
    assert len(code) == 2 + 30 + len("TFTSet18")

    decoded = decode_team_code(code, mapping, asset_lookup=asset_lookup)
    assert decoded.version == "02"
    assert decoded.tft_set == "TFTSet18"
    assert decoded.unknown_codes == []
    assert [c.character_id for c in decoded.champions] == [
        "DA_Ahri18",
        "DA_Jax18",
        "DA_Gromp18_AP",
    ]
    assert decoded.champions[0].name == "阿璃"
    assert decoded.champions[0].icon_url == "https://example.com/ahri.png"
    assert decoded.champions[1].name == "賈克斯"


def test_encode_strict_rejects_unknown_champion() -> None:
    with pytest.raises(ValueError, match="Unknown champion"):
        encode_team_code(["MISSING_UNIT"], {"DA_Ahri18": 1015}, tft_set=18, strict=True)


def test_decode_rejects_invalid_code() -> None:
    with pytest.raises(ValueError, match="Invalid v2 Team Planner Code"):
        decode_team_code("not-a-valid-code", {})
