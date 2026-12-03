"""Per-term signals beyond the video grid, read from an unfiltered TikTok Studio search.

* AI Creation Insights (Top tab): popularity 0-100, content saturation 0-100, optional
  badge ("Hot"), and "Creators are posting about" subtopics with percentages. The panel
  is not in the accessibility tree, so it is read from a screenshot with macOS Vision
  (ocr/vision_ocr, built from ocr/vision_ocr.swift).
* "People also search for" (Top tab, only shown without filters).
* Hashtags tab: hashtag names with their total post counts ("899.4K posts"). Collected
  daily, the difference is a posting-velocity signal.

The Sounds tab returned "No results found" for every term tried (2026-12-01), so it is
not collected.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import studio_grid as sg

HERE = Path(__file__).resolve().parent
OCR_BIN = HERE / "ocr" / "vision_ocr"
COUNT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([KMB]?)\b", re.IGNORECASE)
PCT_RE = re.compile(r"(\d{1,3})\s*%")


def parse_count(text: str) -> int | None:
    m = COUNT_RE.search(text or "")
    if not m:
        return None
    mult = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[m.group(2).upper()]
    return int(round(float(m.group(1).replace(",", ".")) * mult))


# ---------------------------------------------------------------- OCR
def ensure_ocr() -> None:
    src = OCR_BIN.with_suffix(".swift")
    if not OCR_BIN.exists() or OCR_BIN.stat().st_mtime < src.stat().st_mtime:
        subprocess.run(["swiftc", "-O", str(src), "-o", str(OCR_BIN)], check=True)


def ocr(png: Path, crop: tuple[int, int, int, int] | None = None) -> list[dict]:
    ensure_ocr()
    cmd = [str(OCR_BIN), str(png), *(map(str, crop) if crop else [])]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def parse_insights(lines: list[dict], mid_x: int) -> dict:
    """Turn OCR lines of the Insights panel into numbers. mid_x splits the two score columns."""
    def find(label: str):
        return next((l for l in lines if l["text"].strip().lower().startswith(label)), None)

    def score_below(head: dict | None, left: bool) -> int | None:
        if head is None:
            return None
        cands = [
            l for l in lines
            if re.fullmatch(r"\d{1,3}", l["text"].strip())
            and 0 < l["y"] - head["y"] < 90
            and ((l["x"] < mid_x) if left else (l["x"] >= mid_x))
            and l["text"].strip() != "100"
        ]
        cands.sort(key=lambda l: l["y"])
        return int(cands[0]["text"].strip()) if cands else None

    pop, sat = find("popularity"), find("content saturation")
    badge = ""
    if pop is not None:
        for l in lines:
            if l is not pop and abs(l["y"] - pop["y"]) < 18 and pop["x"] + pop["w"] < l["x"] < mid_x:
                badge = l["text"].strip()
    subtopics = []
    head = find("creators are posting about")
    if head is not None:
        below = [l for l in lines if l["y"] > head["y"] + head["h"] and "post now" not in l["text"].lower()]
        labels = [l for l in below if l["x"] < mid_x and not PCT_RE.search(l["text"])]
        pcts = [l for l in below if l["x"] >= mid_x and PCT_RE.search(l["text"])]
        for lab in sorted(labels, key=lambda l: l["y"]):
            near = min(pcts, key=lambda p: abs(p["y"] - lab["y"]), default=None)
            if near is not None and abs(near["y"] - lab["y"]) < 25:
                subtopics.append({"label": lab["text"].strip(), "pct": int(PCT_RE.search(near["text"]).group(1))})
    return {
        "popularity": score_below(pop, left=True),
        "saturation": score_below(sat, left=False),
        "badge": badge,
        "subtopics": subtopics,
    }


def ocr_panel(png: Path, w: int, top: int, bottom: int) -> list[dict]:
    """OCR the panel, then re-read the percentage column on its own.

    Next to each percentage sits a "V" chevron; in a full-panel crop Vision sometimes
    drops "53%" or reads only the chevron. A narrow crop that stops before the chevron
    (x 70%-89% of the width) reads the numbers reliably.
    """
    lines = ocr(png, (0, top, w, max(bottom - top, 50)))
    head = next((l for l in lines if l["text"].lower().startswith("creators are posting")), None)
    if head is None:
        return lines
    col_top = head["y"] + head["h"]
    col = ocr(png, (int(w * 0.70), col_top, int(w * 0.19), max(bottom - col_top, 20)))
    col = [l for l in col if PCT_RE.search(l["text"])]
    if not col:
        return lines
    keep = [l for l in lines if not (l["y"] > col_top and l["x"] >= w // 2)]
    return keep + col


# ---------------------------------------------------------------- screens
def read_insights(dev: sg.Device, png: Path, tries: int = 4) -> dict | None:
    """Top tab must be selected and scrolled to the top. None when the panel is absent."""
    w, _ = dev.screen_size()
    result = None
    for attempt in range(tries):
        root = dev.dump()
        post = next((n for n in root.iter("node") if n.get("content-desc", "").strip() == "Post now"), None)
        if post is None:
            if attempt >= 1:
                return None
            time.sleep(2)
            continue
        chips = list(sg.find(root, rid_="d9p"))
        top = max((sg.bounds(c)[3] for c in chips), default=240) + 4
        bottom = sg.bounds(post)[1]
        dev.screenshot(png)
        lines = ocr_panel(png, w, top, bottom)
        result = parse_insights(lines, mid_x=w // 2)
        result["raw"] = [l["text"] for l in lines]
        result["pct_sum"] = sum(s["pct"] for s in result["subtopics"])
        # Subtopic shares add up to ~100; less means a row was misread or still loading.
        if result["popularity"] is not None and result["saturation"] is not None and 95 <= result["pct_sum"] <= 105:
            return result
        time.sleep(2)  # panel still loading (skeleton rows)
    return result


def read_related(dev: sg.Device, max_scrolls: int = 4) -> list[str]:
    w, h = dev.screen_size()
    seen: list[str] = []
    for _ in range(max_scrolls):
        root = dev.dump()
        if sg.first(root, rid_="mjl") is not None:
            break
        dev.swipe(w // 2, int(h * 0.75), w // 2, int(h * 0.45), 450, wait=1.2)
    else:
        return seen
    for _ in range(6):  # the row scrolls horizontally
        items = list(sg.find(root, rid_="oya"))
        new = [n.get("text", "") for n in items if n.get("text") and n.get("text") not in seen]
        seen.extend(new)
        if not items or not new:
            break
        y = sg.center(items[0])[1]
        dev.swipe(int(w * 0.85), y, int(w * 0.15), y, 400, wait=1)
        root = dev.dump()
    return seen


def read_hashtags(dev: sg.Device, max_rows: int = 40, max_scrolls: int = 6) -> list[dict]:
    root = dev.dump()
    tab = sg.first(root, text="Hashtags")
    if tab is None:
        return []
    dev.tap(*sg.center(tab), wait=3)
    w, h = dev.screen_size()
    rows: dict[str, dict] = {}
    for _ in range(max_scrolls):
        root = dev.dump()
        counts = list(sg.find(root, rid_="pvm"))
        new = 0
        for name in sg.find(root, rid_="pjh"):
            tag = name.get("text", "").strip().lstrip("#")
            if not tag or tag in rows:
                continue
            x1, y1, _, _ = sg.bounds(name)
            cnt = next((c for c in counts if 0 < sg.bounds(c)[1] - y1 < 60 and abs(sg.bounds(c)[0] - x1) < 10), None)
            text = cnt.get("text", "") if cnt is not None else ""
            rows[tag] = {"hashtag": tag, "posts_text": text, "posts": parse_count(text), "position": len(rows)}
            new += 1
        if not new or len(rows) >= max_rows or any(sg.first(root, text=t) is not None for t in sg.END_TEXTS):
            break
        dev.swipe(w // 2, int(h * 0.80), w // 2, int(h * 0.30), 450, wait=1.5)
    return list(rows.values())[:max_rows]


def collect_extras(dev: sg.Device, term: str, png: Path) -> dict:
    sg.run_search(dev, term)
    sg.select_tab(dev, "top")
    insights = read_insights(dev, png)
    related = read_related(dev)
    hashtags = read_hashtags(dev)
    return {"insights": insights, "related": related, "hashtags": hashtags}


if __name__ == "__main__":
    import sys

    dev = sg.Device("127.0.0.1:6555", None)
    sg.ensure_app(dev)
    term = " ".join(sys.argv[1:]) or "dubai chocolate"
    out = collect_extras(dev, term, HERE / "data" / f"insights_{sg.slug(term)}.png")
    print(json.dumps(out, indent=1, ensure_ascii=False))
