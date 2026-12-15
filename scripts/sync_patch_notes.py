"""Sync latest US Riot TFT Patch Notes & Mid-Patch Updates (hotfixes) into PostgreSQL.

Also writes an illustrated Traditional Chinese Markdown report for the latest hotfix/patch.

Usage:
    uv run python scripts/sync_patch_notes.py --articles 1 --export-dir reports/patches
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clients.patch_notes import RiotPatchNotesClient  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.services.patch_parser import render_patch_markdown, sync_latest_patch_notes  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description="Sync US Riot TFT patch notes & hotfixes.")
    parser.add_argument("--articles", type=int, default=1, help="Number of recent patch articles")
    parser.add_argument(
        "--export-dir",
        default=None,
        help="Optional directory to write illustrated Markdown patch reports",
    )
    args = parser.parse_args()

    await init_db()

    try:
        async with RiotPatchNotesClient() as client, AsyncSessionLocal() as session:
            result = await sync_latest_patch_notes(
                session=session, client=client, max_articles=args.articles
            )

        print("=== US Riot TFT Patch Notes Sync ===")
        print(f"Articles checked : {result.articles_checked}")
        print(f"Created          : {result.created}")
        print(f"Updated          : {result.updated}")
        print(f"Unchanged        : {result.unchanged}")

        for rel in result.releases:
            kind = "HOTFIX" if rel.is_hotfix else "PATCH"
            linked = sum(1 for c in rel.changes if c.icon_url)
            print(
                f"\n[{kind}] {rel.patch_tag} | {rel.title} | "
                f"date={rel.released_at.strftime('%Y-%m-%d')} | "
                f"changes={len(rel.changes)} (with icon: {linked})"
            )
            for ch in rel.changes[:8]:
                icon_mark = "🖼️" if ch.icon_url else "  "
                print(
                    f"  {icon_mark} [{ch.category:<8}] {ch.zh_tw_name} ({ch.en_name}) "
                    f"{ch.direction_label}: {'; '.join(ch.lines_zh_tw[:2])}"
                )

            if args.export_dir:
                out_dir = Path(args.export_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                out_file = out_dir / f"{rel.patch_tag}.md"
                out_file.write_text(render_patch_markdown(rel), encoding="utf-8")
                print(f"  -> Exported Markdown: {out_file}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
