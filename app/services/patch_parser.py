import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.patch_notes import RawPatchArticle, RiotPatchNotesClient
from app.db.repository import BilingualEntity, get_bilingual_entity_lookup, upsert_patch_release


class PatchChangeEntry(BaseModel):
    category: str  # "champion" | "trait" | "item" | "augment" | "system" | "bugfix" | "other"
    section: str
    api_id: str | None = None
    en_name: str
    zh_tw_name: str
    icon_url: str | None = None
    direction: str  # "buff" | "nerf" | "adjust" | "bugfix"
    direction_label: str
    lines_en: list[str]
    lines_zh_tw: list[str]


class PatchReleaseOut(BaseModel):
    patch_tag: str
    base_patch: str
    title: str
    is_hotfix: bool
    released_at: datetime
    source_url: str
    content_hash: str
    changes: list[PatchChangeEntry]
    raw_summary: str = ""


class PatchSyncResult(BaseModel):
    articles_checked: int
    created: list[str]
    updated: list[str]
    unchanged: list[str]
    releases: list[PatchReleaseOut]


DIRECTION_LABELS = {
    "buff": "🟢 增強",
    "nerf": "🔴 削弱",
    "adjust": "🟡 調整",
    "bugfix": "🔧 修復",
}

# Ordered longest-first so multi-word TFT terms translate cleanly before single words
_STAT_TRANSLATIONS: list[tuple[str, str]] = [
    ("Attack Damage", "物攻（AD）"),
    ("Ability Power", "魔攻（AP）"),
    ("Attack Speed", "攻速"),
    ("Magic Resist", "魔防"),
    ("Critical Strike Chance", "暴擊率"),
    ("Critical Strike Damage", "暴擊傷害"),
    ("Damage Amplification", "傷害增幅"),
    ("Damage Reduction", "傷害減免"),
    ("Damage Amp", "增傷"),
    ("Durability", "續戰力"),
    ("Omnivamp", "全能吸血"),
    ("Max Health", "最大生命值"),
    ("Health Shield", "生命護盾"),
    ("Max Mana", "最大魔力"),
    ("Starting Mana", "起始魔力"),
    ("Mana Reduction", "魔力減免"),
    ("Base Fame Per Cast", "每次施放基礎名氣"),
    ("Fame Needed", "所需名氣"),
    ("Ability Damage", "技能傷害"),
    ("Spell Damage", "技能傷害"),
    ("True Damage", "真實傷害"),
    ("Magic Damage", "魔法傷害"),
    ("Physical Damage", "物理傷害"),
    ("Bonus Damage", "額外傷害"),
    ("Enhanced Bonuses", "強化加成"),
    ("Number of Decibels", "分貝數"),
    ("3-Star Level", "三星"),
    ("2-Star", "二星"),
    ("3-Star", "三星"),
    ("1-Star", "一星"),
    ("Armor", "護甲"),
    ("Health", "生命值"),
    ("Shield", "護盾"),
    ("Healing", "治療量"),
    ("Heal", "治療"),
    ("Mana", "魔力"),
    ("Damage", "傷害"),
    ("Duration", "持續時間"),
    ("Cooldown", "冷卻時間"),
    ("Range", "攻擊距離"),
    ("Stun", "暈眩"),
    ("Gold", "金幣"),
]

_MONTH_MAP = {
    "JANUARY": 1,
    "FEBRUARY": 2,
    "MARCH": 3,
    "APRIL": 4,
    "MAY": 5,
    "JUNE": 6,
    "JULY": 7,
    "AUGUST": 8,
    "SEPTEMBER": 9,
    "OCTOBER": 10,
    "NOVEMBER": 11,
    "DECEMBER": 12,
}

_DATE_TITLE_RE = re.compile(
    r"\b(JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER)"
    r"\s+(\d{1,2})(?:ST|ND|RD|TH)?\b",
    re.I,
)
_ARROW_NUMS_RE = re.compile(
    r"([\d./]+)\s*(?:%|s|AD/AP|AD|AP)?\s*(?:of\s+[\w/]+\s*)?(?:→|->|=>)\s*([\d./]+)\s*(?:%|s|AD/AP|AD|AP)?",
    re.I,
)
_LOWER_IS_BETTER_KEYWORDS = (
    "mana",
    "cost",
    "cooldown",
    "needed",
    "threshold",
    "requirement",
    "delay",
)


def normalize_entity_name(name: str) -> str:
    """Normalize English entity names for fuzzy matching (e.g. \"Kai’Sa\" -> 'kaisa')."""
    cleaned = name.replace("\u2019", "'").replace("\u2018", "'").replace("\xa0", " ")
    # Remove trailing parenthetical qualifiers like "(4)" or "(Bugfix)"
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    return re.sub(r"[^a-z0-9]", "", cleaned.lower())


def translate_stat_line(line: str) -> str:
    """Translate common English TFT patch-note stat terms to Traditional Chinese."""
    result = line.replace("\xa0", " ").strip()
    result = re.sub(r"(\d+)-Piece", r"\1 羈絆", result, flags=re.I)
    for en_term, zh_term in _STAT_TRANSLATIONS:
        result = re.sub(rf"\b{re.escape(en_term)}\b", zh_term, result, flags=re.I)
    return result


def infer_change_direction(lines: list[str], section: str = "") -> str:
    """Infer whether an entity's changes are a buff, nerf, adjust, or bugfix."""
    if "BUG" in section.upper():
        return "bugfix"

    ups = 0
    downs = 0
    for line in lines:
        lowered = line.lower()
        if "fixed a bug" in lowered or "bugfix" in lowered or "no longer" in lowered:
            continue
        invert = any(kw in lowered for kw in _LOWER_IS_BETTER_KEYWORDS) and (
            "mana reduction" not in lowered and "cost reduction" not in lowered
        )
        for m in _ARROW_NUMS_RE.finditer(line):
            old_vals = [float(x) for x in m.group(1).split("/") if x]
            new_vals = [float(x) for x in m.group(2).split("/") if x]
            if not old_vals or not new_vals:
                continue
            old_avg = sum(old_vals) / len(old_vals)
            new_avg = sum(new_vals) / len(new_vals)
            if new_avg > old_avg:
                if invert:
                    downs += 1
                else:
                    ups += 1
            elif new_avg < old_avg:
                if invert:
                    ups += 1
                else:
                    downs += 1

    if ups > 0 and downs == 0:
        return "buff"
    if downs > 0 and ups == 0:
        return "nerf"
    if ups > 0 and downs > 0:
        return "adjust"
    if any("fix" in ln.lower() for ln in lines):
        return "bugfix"
    return "adjust"


def parse_hotfix_date(title: str, base_published_at: datetime) -> datetime:
    """Parse a Mid-Patch Update heading like 'DECEMBER 8TH' into a UTC datetime."""
    m = _DATE_TITLE_RE.search(title)
    if not m:
        return base_published_at
    month = _MONTH_MAP[m.group(1).upper()]
    day = int(m.group(2))
    year = base_published_at.year
    # Handle Dec -> Jan year rollover cleanly
    if base_published_at.month == 12 and month == 1:
        year += 1
    elif base_published_at.month == 1 and month == 12:
        year -= 1
    return datetime(year, month, day, 18, 0, 0, tzinfo=UTC)


def _infer_section_category(section_heading: str) -> str | None:
    upper = section_heading.upper()
    if "UNIT" in upper or "CHAMPION" in upper:
        return "champion"
    if "TRAIT" in upper:
        return "trait"
    if "ITEM" in upper or "ARTIFACT" in upper or "RADIANT" in upper:
        return "item"
    if "AUGMENT" in upper:
        return "augment"
    if "BUG" in upper:
        return "bugfix"
    if "SYSTEM" in upper or "ENCOUNTER" in upper:
        return "system"
    return None


class _NestedPatchListParser(HTMLParser):
    """Lightweight HTML parser for Riot's <h2> + nested <ul><li> patch-note format."""

    def __init__(self, initial_section: str = "") -> None:
        super().__init__()
        self.current_section = initial_section
        self.in_heading = False
        self.heading_buf: list[str] = []

        self.ul_depth = 0
        self.top_li_buf: list[str] = []
        self.sub_li_buf: list[str] = []
        self.in_sub_li = False

        self.current_entity: str | None = None
        self.current_sub_lines: list[str] = []
        # Output: list of (section_heading, entity_name, list_of_change_lines)
        self.records: list[tuple[str, str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4"):
            self.in_heading = True
            self.heading_buf = []
        elif t == "ul":
            if self.ul_depth == 1 and self.top_li_buf:
                # Entering nested <ul> inside a top-level <li> -> flush entity name!
                self.current_entity = "".join(self.top_li_buf).replace("\xa0", " ").strip()
                self.top_li_buf = []
            self.ul_depth += 1
        elif t == "li":
            if self.ul_depth == 1:
                self.top_li_buf = []
                self.current_entity = None
                self.current_sub_lines = []
            elif self.ul_depth >= 2:
                self.in_sub_li = True
                self.sub_li_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4") and self.in_heading:
            self.in_heading = False
            heading_text = "".join(self.heading_buf).replace("\xa0", " ").strip()
            if heading_text:
                self.current_section = heading_text
        elif t == "li":
            if self.ul_depth >= 2 and self.in_sub_li:
                self.in_sub_li = False
                line = " ".join("".join(self.sub_li_buf).replace("\xa0", " ").split())
                if line:
                    self.current_sub_lines.append(line)
            elif self.ul_depth == 1:
                if self.current_entity and self.current_sub_lines:
                    self.records.append(
                        (self.current_section, self.current_entity, list(self.current_sub_lines))
                    )
                else:
                    flat = " ".join("".join(self.top_li_buf).replace("\xa0", " ").split())
                    if flat and ":" in flat:
                        ent, rest = flat.split(":", 1)
                        if ent.strip() and rest.strip():
                            self.records.append(
                                (self.current_section, ent.strip(), [rest.strip()])
                            )
                self.current_entity = None
                self.current_sub_lines = []
                self.top_li_buf = []
        elif t == "ul":
            self.ul_depth = max(0, self.ul_depth - 1)

    def handle_data(self, data: str) -> None:
        if self.in_heading:
            self.heading_buf.append(data)
        elif self.in_sub_li:
            self.sub_li_buf.append(data)
        elif self.ul_depth == 1:
            self.top_li_buf.append(data)


def _match_bilingual_entity(
    en_name: str,
    section_cat: str | None,
    entity_lookup: Mapping[tuple[str, str], BilingualEntity],
) -> tuple[BilingualEntity | None, str]:
    """Match an English name to a BilingualEntity (exact match first, then longest prefix).

    Returns (entity, remainder_text) where remainder_text captures stat details when Riot
    writes flat lines like "Seraphine 3-star Ability Damage: 1240 AP -> 1160 AP".
    """
    norm = normalize_entity_name(en_name)
    if not norm:
        return None, ""
    if section_cat and (section_cat, norm) in entity_lookup:
        return entity_lookup[(section_cat, norm)], ""
    for cat in ("champion", "trait", "item"):
        if (cat, norm) in entity_lookup:
            return entity_lookup[(cat, norm)], ""

    # Prefix match on token boundaries (longest English entity name first)
    cleaned_raw = en_name.replace("\u2019", "'").replace("\u2018", "'").replace("\xa0", " ").strip()
    lowered_raw = cleaned_raw.lower()
    candidates = sorted(
        entity_lookup.values(),
        key=lambda e: len(e.en_name),
        reverse=True,
    )
    for ent in candidates:
        ent_low = ent.en_name.lower()
        if len(ent_low) < 3:
            continue
        if lowered_raw.startswith(ent_low + " "):
            remainder = cleaned_raw[len(ent.en_name) :].strip(" -:")
            return ent, remainder
    return None, ""


def parse_patch_html_changes(
    html_body: str,
    entity_lookup: Mapping[tuple[str, str], BilingualEntity],
    initial_section: str = "",
) -> list[PatchChangeEntry]:
    """Parse Riot patch HTML into structured entity-linked bilingual balance entries."""
    parser = _NestedPatchListParser(initial_section=initial_section)
    parser.feed(html_body)

    # Merge consecutive/flat lines that resolve to the same entity (e.g. multiple Yone bullets)
    merged_order: list[tuple[str, str, str]] = []
    merged_data: dict[tuple[str, str, str], dict] = {}

    for section, en_name, lines in parser.records:
        section_cat = _infer_section_category(section)
        matched, remainder = _match_bilingual_entity(en_name, section_cat, entity_lookup)

        canonical_en = matched.en_name if matched else en_name
        category = matched.category if matched else (section_cat or "other")
        zh_name = matched.zh_tw_name if matched else en_name
        api_id = matched.api_id if matched else None
        icon_url = matched.icon_url if matched else None

        expanded_lines = [f"{remainder}: {ln}" if remainder else ln for ln in lines]
        merge_key = (category, api_id or canonical_en.lower(), section or initial_section)

        if merge_key not in merged_data:
            merged_order.append(merge_key)
            merged_data[merge_key] = {
                "category": category,
                "section": section or initial_section or "GENERAL",
                "api_id": api_id,
                "en_name": canonical_en,
                "zh_tw_name": zh_name,
                "icon_url": icon_url,
                "lines_en": [],
            }
        merged_data[merge_key]["lines_en"].extend(expanded_lines)

    entries: list[PatchChangeEntry] = []
    for key in merged_order:
        item = merged_data[key]
        lines_en = item["lines_en"]
        direction = infer_change_direction(lines_en, section=item["section"])
        entries.append(
            PatchChangeEntry(
                category=item["category"],
                section=item["section"],
                api_id=item["api_id"],
                en_name=item["en_name"],
                zh_tw_name=item["zh_tw_name"],
                icon_url=item["icon_url"],
                direction=direction,
                direction_label=DIRECTION_LABELS[direction],
                lines_en=lines_en,
                lines_zh_tw=[translate_stat_line(ln) for ln in lines_en],
            )
        )
    return entries


def parse_plain_hotfix_text(
    raw_text: str,
    entity_lookup: Mapping[tuple[str, str], BilingualEntity],
) -> list[PatchChangeEntry]:
    """Parse manually pasted English hotfix text (e.g. from X/Twitter) into bilingual entries."""
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    entries: list[PatchChangeEntry] = []
    current_section = "HOTFIX"

    for line in lines:
        cleaned = line.lstrip("-•* ").strip()
        if ":" not in cleaned:
            if len(cleaned) <= 32 and cleaned.isupper():
                current_section = cleaned
            continue
        ent, rest = cleaned.split(":", 1)
        ent = ent.strip()
        rest = rest.strip()
        if not ent or not rest:
            continue
        section_cat = _infer_section_category(current_section)
        matched, remainder = _match_bilingual_entity(ent, section_cat, entity_lookup)
        full_rest = f"{remainder}: {rest}" if remainder else rest
        direction = infer_change_direction([full_rest], section=current_section)
        entries.append(
            PatchChangeEntry(
                category=matched.category if matched else (section_cat or "other"),
                section=current_section,
                api_id=matched.api_id if matched else None,
                en_name=matched.en_name if matched else ent,
                zh_tw_name=matched.zh_tw_name if matched else ent,
                icon_url=matched.icon_url if matched else None,
                direction=direction,
                direction_label=DIRECTION_LABELS[direction],
                lines_en=[full_rest],
                lines_zh_tw=[translate_stat_line(full_rest)],
            )
        )
    return entries


def render_patch_markdown(release: PatchReleaseOut) -> str:
    """Render an illustrated Traditional Chinese Markdown report for a patch or hotfix."""
    badge = "🔥 熱補丁（Hotfix）" if release.is_hotfix else "📦 正式版本更新"
    date_str = release.released_at.strftime("%Y-%m-%d")
    out: list[str] = [
        f"# {badge} — {release.title}",
        "",
        f"- **版本標籤**：`{release.patch_tag}`",
        f"- **發布日期**：{date_str}",
        f"- **官方來源（美版）**：{release.source_url}",
        f"- **收錄改動條目**：{len(release.changes)} 項",
        "",
    ]

    cat_order = [
        ("trait", "✨ 羈絆改動"),
        ("champion", "⚔️ 英雄改動"),
        ("item", "🛡️ 裝備與神器改動"),
        ("augment", "💎 增幅裝置改動"),
        ("system", "⚙️ 系統機制改動"),
        ("bugfix", "🔧 Bug 修復"),
        ("other", "📌 其他改動"),
    ]

    for cat_key, cat_title in cat_order:
        cat_items = [c for c in release.changes if c.category == cat_key]
        if not cat_items:
            continue
        out.append(f"## {cat_title}")
        out.append("")
        for item in cat_items:
            img_md = f'<img src="{item.icon_url}" width="28" /> ' if item.icon_url else ""
            title_name = (
                f"{item.zh_tw_name}（{item.en_name}）"
                if item.zh_tw_name != item.en_name
                else item.en_name
            )
            out.append(f"### {img_md}{title_name} — {item.direction_label}")
            for zh_line in item.lines_zh_tw:
                out.append(f"- {zh_line}")
            out.append("")

    return "\n".join(out).strip() + "\n"


def _hash_content(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_releases_from_article(
    article: RawPatchArticle,
    entity_lookup: Mapping[tuple[str, str], BilingualEntity],
) -> list[PatchReleaseOut]:
    """Convert a scraped Riot US Patch Notes article into base + hotfix PatchReleaseOut records."""
    releases: list[PatchReleaseOut] = []

    # 1. Each Mid-Patch Update (Hotfix) becomes its own timestamped release entry
    for hf in article.hotfixes:
        hf_dt = parse_hotfix_date(hf.entry_title, article.published_at)
        hf_tag = f"{article.patch_version}-hotfix-{hf_dt.strftime('%Y-%m-%d')}"
        changes = parse_patch_html_changes(
            hf.html_body, entity_lookup=entity_lookup, initial_section="MID-PATCH"
        )
        releases.append(
            PatchReleaseOut(
                patch_tag=hf_tag,
                base_patch=article.patch_version,
                title=f"Patch {article.patch_version} 熱補丁 ({hf.entry_title})",
                is_hotfix=True,
                released_at=hf_dt,
                source_url=article.url,
                content_hash=_hash_content(hf.html_body),
                changes=changes,
                raw_summary=f"Mid-Patch Update {hf.entry_title} ({len(changes)} changes)",
            )
        )

    # 2. Base patch release combining all non-hotfix balance sections
    base_changes: list[PatchChangeEntry] = []
    combined_html_parts: list[str] = []
    for sec in article.sections:
        if any(
            skip in sec.blade_title.upper()
            for skip in ("COSMETICS", "TOUR COLLECTION", "MOBILE PATCHING", "APPRECIATION")
        ):
            continue
        combined_html_parts.append(sec.html_body)
        base_changes.extend(
            parse_patch_html_changes(
                sec.html_body, entity_lookup=entity_lookup, initial_section=sec.entry_title
            )
        )

    releases.append(
        PatchReleaseOut(
            patch_tag=article.patch_version,
            base_patch=article.patch_version,
            title=article.title,
            is_hotfix=False,
            released_at=article.published_at,
            source_url=article.url,
            content_hash=_hash_content("\n".join(combined_html_parts) or article.intro_html),
            changes=base_changes,
            raw_summary=f"Base Patch {article.patch_version} ({len(base_changes)} changes)",
        )
    )
    return releases


async def sync_latest_patch_notes(
    session: AsyncSession,
    client: RiotPatchNotesClient,
    max_articles: int = 1,
) -> PatchSyncResult:
    """Scrape latest US Riot TFT patch notes & hotfixes, link bilingual icons, and persist."""
    entity_lookup = await get_bilingual_entity_lookup(session)
    articles = await client.list_recent_patch_articles(limit=max_articles)

    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    all_releases: list[PatchReleaseOut] = []

    for article_ref in articles:
        raw_article = await client.fetch_patch_article(article_ref)
        releases = build_releases_from_article(raw_article, entity_lookup)
        for rel in releases:
            status = await upsert_patch_release(
                session=session,
                patch_tag=rel.patch_tag,
                base_patch=rel.base_patch,
                title=rel.title,
                is_hotfix=rel.is_hotfix,
                released_at=rel.released_at,
                source_url=rel.source_url,
                content_hash=rel.content_hash,
                changes=[c.model_dump() for c in rel.changes],
                raw_summary=rel.raw_summary,
            )
            if status == "created":
                created.append(rel.patch_tag)
            elif status == "updated":
                updated.append(rel.patch_tag)
            else:
                unchanged.append(rel.patch_tag)
            all_releases.append(rel)

    await session.commit()
    return PatchSyncResult(
        articles_checked=len(articles),
        created=created,
        updated=updated,
        unchanged=unchanged,
        releases=all_releases,
    )
