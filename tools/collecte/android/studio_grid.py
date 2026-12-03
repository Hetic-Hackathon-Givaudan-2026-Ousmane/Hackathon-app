#!/usr/bin/env python3
"""Collect TikTok Studio (Android) search results by scrolling the result grid.

Drives com.ss.android.tt.creator over plain adb (`input` + `uiautomator dump`), so
nothing is installed on the device. For each term it runs the search, applies the
sort / date / region filters from the chip row, scrolls the grid and reads every
card from the UI dump:

    desc  -> caption with hashtags     any -> handle
    pym   -> date label ("14h ago")    hie -> like count ("x28.5K", leading glyph)

Cards carry no video id; rows are keyed by (handle, caption). The date label is
converted to an approximate posted_at using the collection time.
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

PKG = "com.ss.android.tt.creator"
RID = PKG + ":id/"
ADB = os.environ.get("ADB") or str(Path.home() / "Library/Android/sdk/platform-tools/adb")
NIDUMP_OUT = "/data/local/tmp/nidump.xml"
NIDUMP_CP = "CLASSPATH=/data/local/tmp/nidump.dex:/system/framework/uiautomator.jar"
NIDUMP_CMD = f"{NIDUMP_CP} app_process /system/bin NiDump {NIDUMP_OUT} 300"

DATE_OPTIONS = {
    "all": "All",
    "24h": "Past 24 hours",
    "week": "This week",
    "month": "This month",
    "3months": "Last 3 months",
    "6months": "Last 6 months",
}
SORT_OPTIONS = {"relevance": "Relevance", "likes": "Like count", "date": "Date posted"}
TABS = {"top": "Top", "videos": "Videos"}
END_TEXTS = {"No more results", "Başka sonuç yok"}
LOGIN_TEXTS = {"Please log in and try again", "Login to continue using search"}
HASHTAG_RE = re.compile(r"#([\wÀ-ɏ]+)", re.UNICODE)
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
AGO_RE = re.compile(r"^(\d+)\s*([smhdw])\s+ago$", re.IGNORECASE)
AGO_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


@dataclass
class Card:
    handle: str
    caption: str
    date_label: str = ""
    posted_at_approx: str = ""
    likes_text: str = ""
    likes: int | None = None
    hashtags: list[str] = field(default_factory=list)
    term: str = ""
    tab: str = ""
    sort: str = ""
    date_filter: str = ""
    region: str = ""
    seen_at: str = ""


# ---------------------------------------------------------------- adb helpers
class Device:
    def __init__(self, serial: str, dump_dir: Path | None, use_nidump: bool = True):
        self.serial = serial
        self.dump_dir = dump_dir
        self.n = 0
        self.use_nidump = use_nidump

    def adb(self, *args: str, timeout: float = 30) -> str:
        out = subprocess.run(
            [ADB, "-s", self.serial, *args], capture_output=True, text=True, timeout=timeout
        )
        return out.stdout

    def tap(self, x: int, y: int, wait: float = 1.2) -> None:
        self.adb("shell", "input", "tap", str(x), str(y))
        time.sleep(wait)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 500, wait: float = 1.5) -> None:
        self.adb("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(ms))
        time.sleep(wait)

    def key(self, code: int, wait: float = 1.0) -> None:
        self.adb("shell", "input", "keyevent", str(code))
        time.sleep(wait)

    def type_text(self, text: str) -> None:
        if not text.isascii():
            # `input text` is ASCII-only; NiDump --settext sets the focused field directly.
            b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            res = self.adb("shell", f"{NIDUMP_CP} app_process /system/bin NiDump --settext {b64}")
            if "settext ok" not in res:
                raise RuntimeError(f"could not type {text!r}: {res.strip()[:120]}")
            time.sleep(0.8)
            return
        # `input text` takes %s for spaces and needs shell metacharacters escaped.
        safe = re.sub(r"([\\'\"`$&|;<>()*?!])", r"\\\1", text).replace(" ", "%s")
        self.adb("shell", "input", "text", safe)
        time.sleep(0.8)

    def _raw_dump(self) -> str:
        # NiDump (nidump/NiDump.java) skips uiautomator's idle wait, which never succeeds
        # while the Videos tab autoplays. Falls back to the stock command if it is missing.
        if self.use_nidump:
            res = self.adb("shell", NIDUMP_CMD, timeout=30)
            if "dumped" in res:
                return self.adb("exec-out", "cat", NIDUMP_OUT, timeout=30)
            print(f"  nidump failed, falling back to uiautomator: {res.strip()[:120]}", file=sys.stderr)
            self.use_nidump = False
        return self.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=40)

    def dump(self, tag: str = "") -> ET.Element:
        for attempt in range(4):
            raw = self._raw_dump()
            start, end = raw.find("<?xml"), raw.rfind(">")
            if start >= 0:
                xml = raw[start : end + 1]
                xml = xml.replace("UI hierchary dumped to: /dev/tty", "")
                try:
                    root = ET.fromstring(xml)
                except ET.ParseError:
                    time.sleep(1 + attempt)
                    continue
                if self.dump_dir and tag:
                    self.n += 1
                    (self.dump_dir / f"{self.n:03d}_{tag}.xml").write_text(xml, encoding="utf-8")
                return root
            time.sleep(1 + attempt)
        raise RuntimeError("uiautomator dump failed")

    def screenshot(self, path: Path) -> None:
        data = subprocess.run(
            [ADB, "-s", self.serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=30
        ).stdout
        path.write_bytes(data)

    def screen_size(self) -> tuple[int, int]:
        m = re.search(r"(\d+)x(\d+)", self.adb("shell", "wm", "size"))
        return (int(m.group(1)), int(m.group(2))) if m else (1080, 2340)


def rid(node: ET.Element) -> str:
    return node.get("resource-id", "").removeprefix(RID)


def center(node: ET.Element) -> tuple[int, int]:
    x1, y1, x2, y2 = map(int, BOUNDS_RE.match(node.get("bounds", "")).groups())
    return (x1 + x2) // 2, (y1 + y2) // 2


def bounds(node: ET.Element) -> tuple[int, int, int, int]:
    return tuple(map(int, BOUNDS_RE.match(node.get("bounds", "")).groups()))  # type: ignore[return-value]


def find(root: ET.Element, rid_: str | None = None, desc: str | None = None, text: str | None = None):
    for node in root.iter("node"):
        if rid_ is not None and rid(node) != rid_:
            continue
        if desc is not None and node.get("content-desc") != desc:
            continue
        if text is not None and node.get("text") != text:
            continue
        yield node


def first(root: ET.Element, **kw) -> ET.Element | None:
    return next(find(root, **kw), None)


# ---------------------------------------------------------------- app steps
def likes_to_int(text: str) -> int | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*([KMB]?)", text, re.IGNORECASE)
    if not m:
        return None
    mult = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[m.group(2).upper()]
    return int(round(float(m.group(1).replace(",", ".")) * mult))


def approx_posted(label: str, now: datetime) -> str:
    m = AGO_RE.match(label.strip())
    if m:
        return (now - timedelta(**{AGO_UNITS[m.group(2).lower()]: int(m.group(1))})).isoformat(timespec="minutes")
    for fmt in ("%b %d, %Y", "%B %d, %Y"):  # older posts: "Mar 26, 2025"
        try:
            return datetime.strptime(label.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", label) or re.match(r"^(\d{1,2})-(\d{1,2})$", label)
    if m:
        parts = list(map(int, m.groups()))
        y, mo, d = parts if len(parts) == 3 else [now.year, *parts]
        return datetime(y, mo, d, tzinfo=timezone.utc).date().isoformat()
    return ""


def ensure_app(dev: Device) -> None:
    focus = dev.adb("shell", "dumpsys", "window")
    if PKG not in (re.search(r"mCurrentFocus=.*", focus) or [""])[0]:
        dev.adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
        time.sleep(6)


def open_search(dev: Device) -> None:
    """Get to a screen with the search box (egv), from results or the app home."""
    for _ in range(4):
        root = dev.dump()
        if first(root, rid_="egv") is not None:
            return
        icon = first(root, desc="Search")
        if icon is not None:
            dev.tap(*center(icon), wait=2)
            continue
        if first(root, desc="Home") is not None and first(root, text="Upload") is not None:
            # App home: the top-right search icon is not in the accessibility tree.
            w, h = dev.screen_size()
            dev.tap(int(w * 0.926), int(h * 0.057), wait=2.5)
            continue
        dev.key(4, wait=1.5)  # back out of a video page / sheet
    raise RuntimeError("search box not found; open TikTok Studio search manually once")


def run_search(dev: Device, term: str) -> None:
    open_search(dev)
    root = dev.dump()
    dev.tap(*center(first(root, rid_="egv")), wait=1)
    root = dev.dump()
    clear = first(root, desc="Clear search field")
    if clear is not None:
        dev.tap(*center(clear), wait=0.8)
    dev.type_text(term)
    dev.key(66, wait=4)  # enter
    for _ in range(6):
        root = dev.dump()
        if first(root, rid_="hlq") is not None or first(root, rid_="d9p") is not None:
            return
        time.sleep(1.5)
    raise RuntimeError(f"no results grid for {term!r}")


def chip_row(root: ET.Element) -> list[ET.Element]:
    return list(find(root, rid_="d9p"))


def find_chip(dev: Device, labels: set[str], sort_chip: bool = False) -> ET.Element:
    w, _ = dev.screen_size()
    for direction in ("right", "left", "left", "right", "right"):
        root = dev.dump()
        for chip in chip_row(root):
            desc = chip.get("content-desc", "")
            if sort_chip and not desc and first(chip, desc="Sort") is not None:
                return chip
            if desc in labels:
                return chip
        chips = chip_row(root)
        if not chips:
            break
        y = center(chips[0])[1]
        if direction == "right":  # reveal chips on the left
            dev.swipe(int(w * 0.25), y, int(w * 0.9), y, 400, wait=1)
        else:
            dev.swipe(int(w * 0.85), y, int(w * 0.15), y, 400, wait=1)
    raise RuntimeError(f"filter chip not found: {sorted(labels)[:3]}")


def pick_in_sheet(dev: Device, option: str) -> None:
    w, h = dev.screen_size()
    for _ in range(8):
        root = dev.dump()
        node = first(root, rid_="c1d", desc=option)
        if node is not None:
            dev.tap(*center(node), wait=1)
            save = first(dev.dump(), rid_="mo5")
            if save is not None:
                dev.tap(*center(save), wait=4)
            else:
                time.sleep(3)
            return
        options = list(find(root, rid_="c1d"))
        if not options:
            break
        top, bottom = center(options[0])[1], center(options[-1])[1]
        dev.swipe(w // 2, bottom, w // 2, top, 500, wait=1)  # scroll the sheet
    dev.key(4)
    raise RuntimeError(f"option not in sheet: {option}")


def select_tab(dev: Device, tab: str) -> None:
    root = dev.dump()
    node = first(root, text=TABS[tab])
    if node is None:  # not `or`: a childless Element is falsy
        node = first(root, desc=TABS[tab])
    if node is None:
        raise RuntimeError(f"tab not found: {TABS[tab]}")
    dev.tap(*center(node), wait=3)
    if any(first(dev.dump(), text=t) is not None for t in LOGIN_TEXTS):
        raise RuntimeError(f"{TABS[tab]} tab needs a logged-in TikTok account in the app")


def apply_filters(dev: Device, sort: str, date: str, region: str) -> None:
    if sort != "relevance":
        chip = find_chip(dev, set(SORT_OPTIONS.values()) - {"Date posted"}, sort_chip=True)
        dev.tap(*center(chip), wait=2)
        pick_in_sheet(dev, SORT_OPTIONS[sort])
    if date != "all":
        chip = find_chip(dev, {"Date posted", *DATE_OPTIONS.values()} - {"All"})
        dev.tap(*center(chip), wait=2)
        pick_in_sheet(dev, DATE_OPTIONS[date])
    if region:
        chip = find_chip(dev, {"Regions", region})
        dev.tap(*center(chip), wait=2)
        pick_in_sheet(dev, region)


def read_cards(root: ET.Element) -> list[tuple[str, str, str, str]]:
    """(handle, caption, date_label, likes_text) for every complete card on screen."""
    rows = []
    for card in find(root, rid_="mkm"):
        vals = {}
        for node in card.iter("node"):
            r = rid(node)
            if r in {"desc", "any", "pym", "hie"} and r not in vals:
                vals[r] = node.get("text", "").strip()
        if vals.get("any") and vals.get("desc") is not None:
            rows.append((vals["any"], vals.get("desc", ""), vals.get("pym", ""), vals.get("hie", "")))
    # Fallback: card container id changed; pair labels by position instead.
    if not rows:
        descs = sorted(find(root, rid_="desc"), key=lambda n: bounds(n)[1:2] + bounds(n)[0:1])
        for d in descs:
            x1, y1, x2, _ = bounds(d)

            def near(r: str) -> str:
                cands = [n for n in find(root, rid_=r) if x1 - 10 <= bounds(n)[0] <= x2 and 0 <= bounds(n)[1] - y1 <= 160]
                return cands[0].get("text", "").strip() if cands else ""

            rows.append((near("any"), d.get("text", "").strip(), near("pym"), near("hie")))
    return [r for r in rows if r[0]]


def related_searches(root: ET.Element) -> list[str]:
    return [n.get("text", "") for n in find(root, rid_="oya") if n.get("text")]


def collect(dev: Device, term: str, args, out_rows: list[Card], related: set[str]) -> int:
    run_search(dev, term)
    select_tab(dev, args.tab)
    apply_filters(dev, args.sort, args.date, args.region)
    w, h = dev.screen_size()
    seen: dict[tuple[str, str], Card] = {}
    stall = 0
    region_label = args.region or "All regions"
    for scroll in range(args.max_scrolls + 1):
        root = dev.dump(tag=f"{slug(term)}_s{scroll:03d}" if args.keep_dumps else "")
        now = datetime.now(timezone.utc)
        new = 0
        for handle, caption, label, likes_text in read_cards(root):
            key = (handle.lower(), caption)
            if key in seen:
                # A card first read at the bottom edge can lack its date/likes row.
                old = seen[key]
                if not old.date_label and label:
                    old.date_label, old.posted_at_approx = label, approx_posted(label, now)
                if not old.likes_text and likes_text:
                    old.likes_text, old.likes = likes_text, likes_to_int(likes_text)
                continue
            new += 1
            seen[key] = Card(
                handle=handle,
                caption=caption,
                date_label=label,
                posted_at_approx=approx_posted(label, now),
                likes_text=likes_text,
                likes=likes_to_int(likes_text),
                hashtags=sorted({t.lower() for t in HASHTAG_RE.findall(caption)}),
                term=term,
                tab=args.tab,
                sort=args.sort,
                date_filter=args.date,
                region=region_label,
                seen_at=now.isoformat(timespec="seconds"),
            )
            out_rows.append(seen[key])
        related.update(related_searches(root))
        stall = 0 if new else stall + 1
        print(f"  [{term}] scroll {scroll:3d}: +{new} (total {len(seen)})", file=sys.stderr, flush=True)
        if stall >= args.stall_limit or any(first(root, text=t) is not None for t in END_TEXTS):
            break
        dev.swipe(w // 2, int(h * 0.78), w // 2, int(h * 0.30), 450, wait=args.scroll_wait)
    return len(seen)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "term"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("terms", nargs="+", help="Search terms (non-ASCII goes through NiDump --settext)")
    p.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL", "127.0.0.1:6555"))
    p.add_argument("--tab", choices=TABS, default="videos", help="Videos tab needs login; Top works logged out")
    p.add_argument("--sort", choices=SORT_OPTIONS, default="relevance")
    p.add_argument("--date", choices=DATE_OPTIONS, default="24h")
    p.add_argument("--region", default="", help='Exact label from the Regions sheet, e.g. "France"')
    p.add_argument("--max-scrolls", type=int, default=120)
    p.add_argument("--stall-limit", type=int, default=4, help="Stop after N scrolls with no new cards")
    p.add_argument("--scroll-wait", type=float, default=1.8)
    p.add_argument("--keep-dumps", action="store_true", help="Save every XML dump next to the CSV")
    p.add_argument("--stock-dump", action="store_true", help="Use plain `uiautomator dump` (fails while videos autoplay)")
    p.add_argument("--out-dir", default=str(Path(__file__).with_name("runs")))
    args = p.parse_args()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dump_dir = out_dir / f"dumps_{stamp}" if args.keep_dumps else None
    if dump_dir:
        dump_dir.mkdir()
    dev = Device(args.serial, dump_dir, use_nidump=not args.stock_dump)
    ensure_app(dev)

    rows: list[Card] = []
    related: set[str] = set()
    summary = {}
    for term in args.terms:
        try:
            summary[term] = collect(dev, term, args, rows, related)
        except Exception as exc:  # noqa: BLE001 - keep going with the next term
            summary[term] = f"error: {exc}"
            print(f"  [{term}] {exc}", file=sys.stderr)
            dev.screenshot(out_dir / f"error_{slug(term)}_{stamp}.png")

    base = out_dir / f"studio_{args.tab}_{args.date}_{args.sort}{'_' + slug(args.region) if args.region else ''}_{stamp}"
    with open(f"{base}.csv", "w", newline="", encoding="utf-8") as f:
        fields = list(Card.__dataclass_fields__)
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            d = asdict(row)
            d["hashtags"] = " ".join(d["hashtags"])
            writer.writerow(d)
    Path(f"{base}.json").write_text(
        json.dumps({"args": vars(args), "counts": summary, "related_searches": sorted(related)}, indent=1, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False), file=sys.stderr)
    print(f"{base}.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
