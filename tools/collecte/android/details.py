"""Per-video detail collection in TikTok Studio: open a result card, read its counters,
then the video's Insights sheet (views, comment words) and Creator tab (followers).

Detail page (accessibility tree, exact):
    likes (dh2 / "Like video. 13.1K likes"), comments (cji / "… 94 comments"),
    saves (enk, exact "8,665"), shares ("Share video. N shares"), sound (is3),
    creator display name (title), post date (pvp "· 2025-03-26").
Insights sheet (not in the tree → macOS Vision OCR, see extras.ocr):
    Post tab: Post views, Comments, Likes, Favorites, the key-metric note,
              "Top words used in comments" (word + count, ~5 rows).
    Creator tab: "217.1K followers • 7.0M likes".
"Trends" in that sheet says "device is incompatible" on the emulator; not collected.

About 15 s per video (+4 s when the creator is not cached), so callers cap how many
videos they open.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import extras
import studio_grid as sg

NUM_RE = re.compile(r"(\d+(?:[.,]\d+)*)\s*([KMB])?", re.IGNORECASE)


def to_int(text: str | None) -> int | None:
    """'13.1K' → 13100, '8,665' → 8665, '7.OM' (OCR) → 7000000."""
    if not text:
        return None
    t = re.sub(r"(?<=\d)[Oo]|[Oo](?=\d)|(?<=\.)[Oo]", "0", text.strip())
    m = NUM_RE.search(t)
    if not m:
        return None
    num, unit = m.group(1), (m.group(2) or "").upper()
    if unit:
        value = float(num.replace(",", "."))
    else:
        value = float(num.replace(",", "").replace(".", "")) if re.fullmatch(r"\d{1,3}([.,]\d{3})+", num) else float(num.replace(",", "."))
    return int(round(value * {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[unit]))


# ---------------------------------------------------------------- detail page
def read_detail_page(root) -> dict:
    out: dict = {}
    for node in root.iter("node"):
        r, desc, text = sg.rid(node), node.get("content-desc", ""), node.get("text", "")
        if desc.startswith("Like video."):
            out.setdefault("likes", to_int(desc.removeprefix("Like video.")))
        elif desc.startswith("Read or add comments."):
            out.setdefault("comments", to_int(desc.removeprefix("Read or add comments.")))
        elif desc.startswith("Share video."):
            out.setdefault("shares", to_int(desc.removeprefix("Share video.")))
        elif r == "enk" and text:
            out.setdefault("saves", to_int(text))
        elif r == "is3" and desc:
            out.setdefault("sound", desc)
        elif r == "title" and text:
            out.setdefault("creator_name", text)
        elif r == "pvp" and text:
            m = re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}-\d{1,2}", text)
            if m:
                out.setdefault("posted_date", m.group(0))
            else:
                out.setdefault("posted_label", text.strip("· ").strip())
    return out


# ---------------------------------------------------------------- insights sheet
METRICS = {"post views": "views", "comments": "comments", "likes": "likes", "favorites": "saves", "shares": "shares"}


def parse_post_tab(lines: list[dict], mid_x: int) -> dict:
    out: dict = {}
    for lab in lines:
        key = METRICS.get(lab["text"].strip().lower())
        if not key:
            continue
        vals = [
            l for l in lines
            if 10 < l["y"] - lab["y"] < 60 and abs(l["x"] - lab["x"]) < 40 and to_int(l["text"]) is not None
        ]
        if vals:
            out[key] = to_int(min(vals, key=lambda l: l["y"])["text"])
    km = next((l for l in lines if l["text"].lower().startswith("key metrics")), None)
    pv = next((l for l in lines if l["text"].strip().lower() == "post views"), None)
    if km and pv:
        note = [l["text"] for l in sorted(lines, key=lambda l: l["y"]) if km["y"] < l["y"] < pv["y"] - 10]
        out["note"] = " ".join(note).strip()
    return out


def parse_comment_words(lines: list[dict], mid_x: int) -> list[dict]:
    head = next((l for l in lines if l["text"].lower().startswith("top words used in comments")), None)
    if head is None:
        return []
    below = [l for l in lines if l["y"] > head["y"] + 15]
    words = [l for l in below if l["x"] < mid_x]
    counts = [l for l in below if l["x"] >= mid_x and re.match(r"^\d+\s*[>›]?\s*$", l["text"].strip())]
    out = []
    for w in sorted(words, key=lambda l: l["y"]):
        c = min(counts, key=lambda l: abs(l["y"] - w["y"]), default=None)
        if c is not None and abs(c["y"] - w["y"]) < 20:
            out.append({"word": w["text"].strip(), "count": int(re.match(r"\d+", c["text"].strip()).group(0))})
    return out


def parse_creator_tab(lines: list[dict]) -> dict:
    for l in lines:
        m = re.search(r"([\d.,OoKMB]+)\s*followers?\s*[•·]\s*([\d.,OoKMB]+)\s*likes?", l["text"], re.IGNORECASE)
        if m:
            return {"followers": to_int(m.group(1)), "creator_likes": to_int(m.group(2))}
    return {}


def read_video_insights(dev: sg.Device, png_dir: Path, key: str, want_creator: bool) -> dict:
    root = dev.dump()
    btn = sg.first(root, rid_="qfi")
    if btn is None:
        return {}
    w, h = dev.screen_size()
    first_lines: list[dict] = []
    for attempt in range(2):
        dev.tap(*sg.center(btn), wait=4)
        png = png_dir / f"{key}_post0.png"
        dev.screenshot(png)
        first_lines = extras.ocr(png)
        if any(l["text"].strip().lower() in ("post views", "key metrics") for l in first_lines):
            break
        # One-time overlays ("Swipe up for more") swallow the tap: dismiss and retry.
        dev.tap(w // 2, int(h * 0.45), wait=1.5)
    else:
        return {}
    out: dict = {}
    words: dict[str, int] = {}
    for i in range(2):
        if i == 0:
            lines = first_lines
        else:
            png = png_dir / f"{key}_post{i}.png"
            dev.screenshot(png)
            lines = extras.ocr(png)
        for k, v in parse_post_tab(lines, w // 2).items():
            out.setdefault(k, v)
        for cw in parse_comment_words(lines, w // 2):
            words.setdefault(cw["word"], cw["count"])
        if i == 0:
            dev.swipe(w // 2, int(h * 0.85), w // 2, int(h * 0.35), 500, wait=2)
    out["comment_words"] = [{"word": k, "count": v} for k, v in words.items()]
    if want_creator:
        dev.tap(int(w * 0.716), int(h * 0.228), wait=3.5)  # "Creator" tab (not in the tree)
        png = png_dir / f"{key}_creator.png"
        dev.screenshot(png)
        out.update(parse_creator_tab(extras.ocr(png)))
    dev.key(4, wait=1.5)  # close the sheet
    return out


# ---------------------------------------------------------------- grid walk
def back_to_grid(dev: sg.Device) -> None:
    for _ in range(3):
        root = dev.dump()
        if sg.first(root, rid_="mkm") is not None or sg.first(root, rid_="hlq") is not None:
            return
        dev.key(4, wait=1.5)
    raise RuntimeError("could not return to the results grid")


def collect_details(
    dev: sg.Device,
    term: str,
    tab: str,
    date: str,
    limit: int,
    png_dir: Path,
    skip: set[tuple[str, str]],
    creator_cached,
    max_scrolls: int = 30,
) -> list[dict]:
    """Open up to `limit` result cards (grid order) that are not in `skip`."""
    sg.run_search(dev, term)
    sg.select_tab(dev, tab)
    sg.apply_filters(dev, "relevance", date, "")
    png_dir.mkdir(parents=True, exist_ok=True)
    w, h = dev.screen_size()
    done: set[tuple[str, str]] = set()
    rows: list[dict] = []
    for _ in range(max_scrolls):
        root = dev.dump()
        cards = list(sg.find(root, rid_="mkm"))
        progressed = False
        for card in cards:
            vals = {sg.rid(n): n.get("text", "").strip() for n in card.iter("node") if sg.rid(n) in {"any", "desc", "pym", "hie"}}
            if not vals.get("any"):
                continue
            key = (vals["any"].lower(), vals.get("desc", ""))
            if key in done or key in skip:
                continue
            x1, y1, x2, y2 = sg.bounds(card)
            if y1 < 230 or y2 > h - 80:  # only fully visible cards
                continue
            done.add(key)
            progressed = True
            dev.tap((x1 + x2) // 2, y1 + (y2 - y1) // 3, wait=3.5)
            if sg.first(dev.dump(), rid_="qfi") is None and sg.first(dev.dump(), text="Insights") is None:
                time.sleep(2)
            row = {"handle": vals["any"], "caption": vals.get("desc", ""), "grid_date": vals.get("pym", ""),
                   "grid_likes": vals.get("hie", ""), "term": term, "tab": tab}
            row.update(read_detail_page(dev.dump()))
            tag = f"{sg.slug(vals['any'])}_{int(time.time())}"
            try:
                ins = read_video_insights(dev, png_dir, tag, want_creator=not creator_cached(vals["any"].lower()))
                for k, v in ins.items():  # detail-page counts are exact; OCR ones are rounded
                    if v is not None and row.get(k) is None:
                        row[k] = v
            except Exception as exc:  # noqa: BLE001 - keep the detail-page numbers
                row["error"] = str(exc)[:200]
            back_to_grid(dev)
            rows.append(row)
            print(f"  [{term}] detail {len(rows)}/{limit}: @{vals['any']} views={row.get('views')} "
                  f"comments={row.get('comments')} saves={row.get('saves')}", flush=True)
            if len(rows) >= limit:
                return rows
            break  # re-dump: the grid may have shifted after coming back
        if progressed:
            continue
        if any(sg.first(root, text=t) is not None for t in sg.END_TEXTS):
            break
        dev.swipe(w // 2, int(h * 0.78), w // 2, int(h * 0.40), 450, wait=1.8)
    return rows
