import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)
_PATCH_NUM_RE = re.compile(r"patch[\s-]+(\d+\.\d+)", re.I)


@dataclass(frozen=True)
class PatchArticleRef:
    patch_version: str
    title: str
    url: str
    published_at: datetime


@dataclass(frozen=True)
class RawPatchSection:
    blade_title: str
    entry_title: str
    html_body: str
    is_hotfix: bool


@dataclass(frozen=True)
class RawPatchArticle:
    patch_version: str
    title: str
    url: str
    published_at: datetime
    intro_html: str
    hotfixes: list[RawPatchSection]
    sections: list[RawPatchSection]


class RiotPatchNotesClient:
    """Async scraper for official US Riot TFT patch notes & Mid-Patch Updates (hotfixes).

    Parses the structured Next.js __NEXT_DATA__ payload embedded on
    teamfighttactics.leagueoflegends.com/en-us/news/game-updates/ so parsing is
    resilient against CSS/layout changes.
    """

    BASE_HOST = "https://teamfighttactics.leagueoflegends.com"
    UPDATES_INDEX_URL = f"{BASE_HOST}/en-us/news/game-updates/"

    def __init__(self, timeout: float = 20.0) -> None:
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TFTAnalyzer/0.1)"},
        )

    async def __aenter__(self) -> "RiotPatchNotesClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _extract_next_data(html: str) -> dict[str, Any]:
        match = _NEXT_DATA_RE.search(html)
        if not match:
            raise ValueError("Could not locate __NEXT_DATA__ JSON payload in Riot webpage.")
        return json.loads(match.group(1))

    async def list_recent_patch_articles(self, limit: int = 5) -> list[PatchArticleRef]:
        """Return the latest official US TFT patch notes articles (excluding YouTube videos)."""
        resp = await self._client.get(self.UPDATES_INDEX_URL)
        resp.raise_for_status()
        data = self._extract_next_data(resp.text)

        found: dict[str, PatchArticleRef] = {}

        def walk(obj: Any) -> None:
            if isinstance(obj, dict):
                action = obj.get("action")
                if "title" in obj and isinstance(action, dict):
                    payload = action.get("payload")
                    raw_url = payload.get("url") if isinstance(payload, dict) else None
                    title = str(obj.get("title", ""))
                    if (
                        isinstance(raw_url, str)
                        and raw_url.startswith("/en-us/news/game-updates/")
                        and "patch" in title.lower()
                        and "rundown" not in title.lower()
                    ):
                        m = _PATCH_NUM_RE.search(title) or _PATCH_NUM_RE.search(raw_url)
                        if m:
                            ver = m.group(1)
                            pub_raw = obj.get("publishedAt")
                            pub_dt = (
                                datetime.fromisoformat(str(pub_raw).replace("Z", "+00:00"))
                                if pub_raw
                                else datetime.now(UTC)
                            )
                            full_url = f"{self.BASE_HOST}{raw_url}"
                            if full_url not in found:
                                found[full_url] = PatchArticleRef(
                                    patch_version=ver,
                                    title=title.strip(),
                                    url=full_url,
                                    published_at=pub_dt,
                                )
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)

        walk(data)
        articles = sorted(found.values(), key=lambda a: a.published_at, reverse=True)
        return articles[:limit]

    async def fetch_patch_article(self, article: PatchArticleRef) -> RawPatchArticle:
        """Fetch and extract Mid-Patch Updates (hotfixes) and balance blades from a patch page."""
        resp = await self._client.get(article.url)
        resp.raise_for_status()
        data = self._extract_next_data(resp.text)

        blades = data.get("props", {}).get("pageProps", {}).get("page", {}).get("blades", [])
        intro_parts: list[str] = []
        hotfixes: list[RawPatchSection] = []
        sections: list[RawPatchSection] = []

        for blade in blades:
            btype = blade.get("type")
            btitle = str(blade.get("title") or "").strip()

            if btype == "patchNotesRichText":
                rt = blade.get("richText", {})
                if isinstance(rt, dict) and rt.get("body"):
                    intro_parts.append(str(rt["body"]))
                continue

            if btype != "characterChanges":
                continue

            is_hotfix_blade = "MID-PATCH" in btitle.upper() or "HOTFIX" in btitle.upper()
            characters = blade.get("characters") or []
            for ch_group in characters:
                for ch in ch_group.get("changes") or []:
                    entry_title = str(ch.get("title") or btitle).strip()
                    desc = ch.get("description")
                    body = ""
                    if isinstance(desc, dict):
                        body = str(desc.get("body") or "")
                    elif isinstance(desc, str):
                        body = desc
                    elif isinstance(ch.get("richText"), dict):
                        body = str(ch["richText"].get("body") or "")
                    if not body:
                        continue

                    sec = RawPatchSection(
                        blade_title=btitle,
                        entry_title=entry_title,
                        html_body=body,
                        is_hotfix=is_hotfix_blade,
                    )
                    if is_hotfix_blade:
                        hotfixes.append(sec)
                    else:
                        sections.append(sec)

        return RawPatchArticle(
            patch_version=article.patch_version,
            title=article.title,
            url=article.url,
            published_at=article.published_at,
            intro_html="\n".join(intro_parts),
            hotfixes=hotfixes,
            sections=sections,
        )
