from datetime import UTC, datetime

from app.db.repository import BilingualEntity
from app.services.patch_parser import (
    infer_change_direction,
    normalize_entity_name,
    parse_hotfix_date,
    parse_patch_html_changes,
    parse_plain_hotfix_text,
    render_patch_markdown,
    translate_stat_line,
)


def _sample_lookup() -> dict[tuple[str, str], BilingualEntity]:
    return {
        ("champion", "kaisa"): BilingualEntity(
            category="champion",
            api_id="DA_Kaisa19",
            en_name="Kai'Sa",
            zh_tw_name="凱莎",
            icon_url="https://ddragon.leagueoflegends.com/cdn/16.24.1/img/tft-champion/DA_Kaisa19.png",
        ),
        ("champion", "illaoi"): BilingualEntity(
            category="champion",
            api_id="DA_Illaoi19",
            en_name="Illaoi",
            zh_tw_name="伊羅旖",
            icon_url="https://ddragon.leagueoflegends.com/cdn/16.24.1/img/tft-champion/DA_Illaoi19.png",
        ),
        ("trait", "kda"): BilingualEntity(
            category="trait",
            api_id="DA_KDA19",
            en_name="K/DA",
            zh_tw_name="K/DA",
            icon_url="https://ddragon.leagueoflegends.com/cdn/16.24.1/img/tft-trait/DA_KDA19.png",
        ),
    }


def test_normalize_and_translate_stat_line() -> None:
    assert normalize_entity_name("Kai’Sa") == "kaisa"
    assert normalize_entity_name("K/DA (4)") == "kda"
    assert translate_stat_line("4-Piece Attack Damage: 20 → 25") == "4 羈絆 物攻（AD）: 20 → 25"


def test_infer_change_direction_handles_cost_inversion() -> None:
    # Lower Fame Needed / Mana is a BUFF!
    assert infer_change_direction(["Fame Needed: 185 → 175"]) == "buff"
    assert infer_change_direction(["Attack Damage: 60 → 50"]) == "nerf"
    assert infer_change_direction(["Health: 800 → 850", "Armor: 50 → 40"]) == "adjust"


def test_parse_hotfix_date() -> None:
    base = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
    assert parse_hotfix_date("DECEMBER 8TH", base).strftime("%Y-%m-%d") == "2026-12-08"
    assert parse_hotfix_date("JANUARY 3RD", base).strftime("%Y-%m-%d") == "2027-01-03"


def test_parse_patch_html_links_zh_tw_and_icons() -> None:
    html = """
    <h2>TRAITS</h2>
    <ul>
      <li>K/DA<ul><li>3-Star Level Mana Reduction: 10% → 8%</li></ul></li>
    </ul>
    <h2>3-COST UNITS</h2>
    <ul>
      <li>Kai’Sa<ul><li>Ability Damage: 200/300/450 → 220/330/500</li></ul></li>
      <li>Illaoi<ul><li>Base Fame Per Cast: 2 → 3</li><li>Fame Needed: 185 → 175</li></ul></li>
    </ul>
    """
    entries = parse_patch_html_changes(html, _sample_lookup())
    assert len(entries) == 3

    kda, kaisa, illaoi = entries
    assert kda.category == "trait"
    assert kda.icon_url and "DA_KDA19.png" in kda.icon_url
    assert kaisa.zh_tw_name == "凱莎"
    assert kaisa.direction == "buff"
    assert kaisa.icon_url and "DA_Kaisa19.png" in kaisa.icon_url
    assert illaoi.zh_tw_name == "伊羅旖"
    assert illaoi.direction == "buff"


def test_parse_plain_hotfix_text_and_render_markdown() -> None:
    entries = parse_plain_hotfix_text(
        "CHAMPIONS\n- Kai'Sa: Attack Speed 0.8 -> 0.85\n", _sample_lookup()
    )
    assert len(entries) == 1
    assert entries[0].zh_tw_name == "凱莎"
    assert entries[0].direction == "buff"

    from app.services.patch_parser import PatchReleaseOut

    rel = PatchReleaseOut(
        patch_tag="19.1-hotfix-2026-12-08",
        base_patch="19.1",
        title="Patch 19.1 熱補丁 (DECEMBER 8TH)",
        is_hotfix=True,
        released_at=datetime(2026, 12, 8, 18, 0, tzinfo=UTC),
        source_url="https://example.com/patch-19-1",
        content_hash="abc",
        changes=entries,
    )
    md = render_patch_markdown(rel)
    assert "凱莎（Kai'Sa）" in md
    assert "DA_Kaisa19.png" in md
    assert "🟢 增強" in md
