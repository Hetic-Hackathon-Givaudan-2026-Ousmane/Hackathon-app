#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.50"]
# ///
"""Collect TikTok search or tag results the way a person does it by hand.

Opens the page in the real Google Chrome (own profile, visible window), scrolls to
the end of the results, reads the page text with its links kept (the same shape a
select-all + copy + paste gives) and turns it into one CSV row per video with
parse_search.py.

While scrolling, the page itself loads the result lists as JSON; those responses
are saved too and used to add exact views, likes, comments, shares, saves and the
sound to each row.

First run:   uv run tiktok_collect.py --login          (log in once, press Enter)
Search:      uv run tiktok_collect.py "dubai chocolate" "pistachio cream"
Tag pages:   uv run tiktok_collect.py --tag dubaichocolate pistachio
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import re
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import Page, async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_search import parse_text  # noqa: E402

PROFILE_DIR = Path.home() / ".passerelle" / "tiktok-chrome-profile"
END_MARKERS = ["No more results", "Başka sonuç yok"]
VIDEO_LINK_SEL = 'a[href*="/video/"], a[href*="/photo/"]'
API_URL_RE = re.compile(r"/api/(?:search/|challenge/item_list)")

# Page text with links kept as [text](href), one line per block element. A link that
# wraps several blocks (a video card) becomes one [line](href) per visible line,
# which is what the browser's copy + paste produced in the manual runs.
PAGE_TEXT_JS = r"""
() => {
  const BLOCK = /^(block|flex|grid|list-item|table|table-row|flow-root)$/;
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'svg', 'SVG', 'IMG', 'VIDEO']);
  const out = [];
  const walk = (node) => {
    if (node.nodeType === 3) { out.push(node.nodeValue); return; }
    if (node.nodeType !== 1 || SKIP.has(node.tagName)) return;
    const cs = getComputedStyle(node);
    if (cs.display === 'none' || cs.visibility === 'hidden') return;
    const block = BLOCK.test(cs.display);
    if (node.tagName === 'A' && node.href) {
      const lines = node.innerText.split('\n').map((s) => s.trim()).filter(Boolean);
      if (lines.length > 1 || block) {
        out.push('\n');
        for (const line of lines) out.push(`[${line}](${node.href})\n`);
      } else if (lines.length) {
        out.push(`[${lines[0]}](${node.href})`);
      }
      return;
    }
    if (node.tagName === 'BR') { out.push('\n'); return; }
    if (block) out.push('\n');
    for (const child of node.childNodes) walk(child);
    if (block) out.push('\n');
  };
  walk(document.body);
  return out.join('').replace(/[ \t]+\n/g, '\n').replace(/\n{2,}/g, '\n');
}
"""

CAPTCHA_JS = r"""
() => [...document.querySelectorAll('[id*="captcha"], [class*="captcha"], [class*="Captcha"]')]
  .some((el) => el.offsetParent !== null && el.getBoundingClientRect().height > 50)
"""

STAT_FIELDS = {
    "views": "playCount",
    "likes": "diggCount",
    "comments": "commentCount",
    "shares": "shareCount",
    "saves": "collectCount",
}
EXTRA_FIELDS = [*STAT_FIELDS, "music_id", "music_title", "music_author", "music_original"]


def page_url(term: str, tag: bool, tab: str) -> str:
    if tag:
        return f"https://www.tiktok.com/tag/{quote(term.lstrip('#').replace(' ', ''))}"
    path = "search/video" if tab == "video" else "search"
    return f"https://www.tiktok.com/{path}?q={quote(term)}"


def slug(term: str) -> str:
    return re.sub(r"\W+", "_", term.lower(), flags=re.UNICODE).strip("_") or "term"


def iter_items(obj):
    """Yield every video object (has id, author and stats) found anywhere in a JSON payload."""
    if isinstance(obj, dict):
        if "id" in obj and "author" in obj and isinstance(obj.get("stats") or obj.get("statsV2"), dict):
            yield obj
            return
        for value in obj.values():
            yield from iter_items(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_items(value)


def item_extras(item: dict) -> dict:
    stats = {**(item.get("statsV2") or {}), **(item.get("stats") or {})}
    music = item.get("music") or {}
    extras = {}
    for column, key in STAT_FIELDS.items():
        try:
            extras[column] = int(stats[key]) if stats.get(key) is not None else ""
        except (TypeError, ValueError):
            extras[column] = ""
    extras.update(
        music_id=str(music.get("id") or ""),
        music_title=music.get("title") or "",
        music_author=music.get("authorName") or "",
        music_original="" if music.get("original") is None else bool(music.get("original")),
    )
    return extras


async def wait_out_captcha(page: Page) -> None:
    if not await page.evaluate(CAPTCHA_JS):
        return
    print("  ! Captcha göründü: tarayıcıda çöz, bekliyorum (en fazla 5 dk)...", flush=True)
    for _ in range(150):
        await page.wait_for_timeout(2000)
        if not await page.evaluate(CAPTCHA_JS):
            print("  captcha geçti, devam.", flush=True)
            await page.wait_for_timeout(2000)
            return
    print("  captcha çözülmedi, bu terimi olduğu kadarıyla bitiriyorum.", flush=True)


async def scroll_to_end(page: Page, max_scrolls: int, stall_limit: int) -> tuple[list[str], int, bool]:
    snapshots: list[str] = []
    last_count, stall, reached_end, n = 0, 0, False, 0
    await page.mouse.move(640, 500)
    for n in range(1, max_scrolls + 1):
        await wait_out_captcha(page)
        await page.mouse.wheel(0, random.randint(1600, 3000))
        await page.wait_for_timeout(random.randint(1300, 2800))
        count = await page.locator(VIDEO_LINK_SEL).count()
        body = await page.evaluate("() => document.body.textContent")
        if any(marker in body for marker in END_MARKERS):
            reached_end = True
            break
        if count > last_count:
            last_count, stall = count, 0
        else:
            stall += 1
            if stall >= stall_limit:
                break
            # a short scroll back up often re-triggers loading; Escape closes a login prompt
            await page.keyboard.press("Escape")
            await page.mouse.wheel(0, -random.randint(400, 900))
            await page.wait_for_timeout(random.randint(1500, 3000))
        if n % 10 == 0:
            snapshots.append(await page.evaluate(PAGE_TEXT_JS))
            print(f"  scroll {n}: {count} video bağlantısı", flush=True)
    snapshots.append(await page.evaluate(PAGE_TEXT_JS))
    return snapshots, n, reached_end


def write_rows(path: Path, hits, api_items: dict[str, dict]) -> int:
    enriched = 0
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = None
        for hit in hits:
            row = asdict(hit)
            row["hashtags"] = " ".join(row["hashtags"])
            row["mentions"] = " ".join(row["mentions"])
            extras = api_items.get(hit.video_id)
            if extras:
                enriched += 1
            row.update(extras or dict.fromkeys(EXTRA_FIELDS, ""))
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(row))
                writer.writeheader()
            writer.writerow(row)
    return enriched


async def collect_term(page: Page, term: str, args, out_dir: Path) -> dict:
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    base = out_dir / f"{'tag' if args.tag else 'search'}_{slug(term)}_{stamp}"
    captured: list[dict] = []

    async def on_response(response):
        if not API_URL_RE.search(response.url):
            return
        try:
            data = await response.json()
        except Exception:  # noqa: BLE001 - non-JSON or aborted responses are skipped
            return
        captured.append({"url": response.url.split("?")[0], "at": time.time(), "data": data})

    handler = lambda r: asyncio.ensure_future(on_response(r))  # noqa: E731
    page.on("response", handler)
    url = page_url(term, args.tag, args.tab)
    print(f"→ {term}: {url}", flush=True)
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(random.randint(3000, 5000))
    await wait_out_captcha(page)
    snapshots, scrolls, reached_end = await scroll_to_end(page, args.max_scrolls, args.stall_limit)
    await page.wait_for_timeout(1500)  # let the last responses finish
    page.remove_listener("response", handler)

    text = "\n".join(snapshots)
    base.with_suffix(".txt").write_text(text, encoding="utf-8")
    with base.with_suffix(".jsonl").open("w", encoding="utf-8") as f:
        for entry in captured:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    api_items = {str(item["id"]): item_extras(item) for entry in captured for item in iter_items(entry["data"])}
    hits = parse_text(text, term)
    enriched = write_rows(base.with_suffix(".csv"), hits, api_items)
    summary = {
        "term": term,
        "videos": len(hits),
        "with_api_stats": enriched,
        "api_only": len(set(api_items) - {h.video_id for h in hits}),
        "scrolls": scrolls,
        "reached_end": reached_end,
        "csv": str(base.with_suffix(".csv")),
    }
    print(
        f"  ✓ {summary['videos']} video, {enriched} tanesinde tam istatistik, "
        f"sona ulaştı={reached_end}, {scrolls} kaydırma → {summary['csv']}",
        flush=True,
    )
    return summary


async def main() -> int:
    parser = argparse.ArgumentParser(description="TikTok arama/etiket sonuçlarını gerçek Chrome ile topla.")
    parser.add_argument("terms", nargs="*", help="Arama terimleri (ya da --tag ile etiketler)")
    parser.add_argument("--tag", action="store_true", help="Terimleri etiket sayfası olarak aç (/tag/...)")
    parser.add_argument("--tab", choices=["top", "video"], default="top", help="Arama sekmesi")
    parser.add_argument("--login", action="store_true", help="Sadece giriş yapmak için tarayıcıyı aç")
    parser.add_argument("--max-scrolls", type=int, default=150)
    parser.add_argument("--stall-limit", type=int, default=6, help="Yeni video gelmeyen kaydırma sayısı sınırı")
    parser.add_argument("--pause", type=int, nargs=2, default=[20, 45], metavar=("MIN", "MAX"),
                        help="Terimler arası bekleme (saniye)")
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / "runs"))
    args = parser.parse_args()
    if not args.login and not args.terms:
        parser.error("en az bir terim ver ya da --login kullan")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            if args.login:
                await page.goto("https://www.tiktok.com/login")
                await asyncio.to_thread(input, "TikTok'a giriş yap, sonra burada Enter'a bas... ")
                return 0
            summaries = []
            for i, term in enumerate(args.terms):
                if i:
                    wait = random.randint(*args.pause)
                    print(f"  {wait} sn bekleniyor...", flush=True)
                    await page.wait_for_timeout(wait * 1000)
                summaries.append(await collect_term(page, term, args, out_dir))
            stamp = datetime.now().strftime("%Y%m%d-%H%M")
            (out_dir / f"summary_{stamp}.json").write_text(
                json.dumps(summaries, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        finally:
            await ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
