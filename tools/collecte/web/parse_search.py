#!/usr/bin/env python3
"""Parse copied TikTok search/tag page text into one row per video.

The text is what the user gets with select-all + copy on a TikTok web results
page, pasted through a rich-text -> markdown conversion, so video cards arrive as:

    [Top liked](https://www.tiktok.com/@handle/video/123)   (optional badge)
    [12.7K](https://www.tiktok.com/@handle/video/123)       (metric shown on the card)
    caption text with [#tag](https://www.tiktok.com/tag/tag) links
    [Display Name](https://www.tiktok.com/@handle)
    1d ago                                                    (relative or M-D date)

The exact upload time is decoded from the video id (its top 32 bits are a unix
timestamp), so the relative date label is kept only for reference.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
VIDEO_URL_RE = re.compile(r"https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9._]+)/(?:video|photo)/(\d+)")
PROFILE_URL_RE = re.compile(r"^https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9._]+)/?(?:\?.*)?$")
TAG_URL_RE = re.compile(r"https?://(?:www\.)?tiktok\.com/tag/")
METRIC_RE = re.compile(r"^\d+(?:[.,]\d+)?[KMB]?$", re.IGNORECASE)
# English ("3h ago") and Turkish ("14 sa önce", "1 g önce", "1 h önce" = 1 week) UI labels.
DATE_LABEL_RE = re.compile(
    r"^(?:\d+\s*[smhdw]\s+ago|\d+\s*(?:sn|dk|sa|g|h|ay|y)\s+önce|just now|az önce"
    r"|\d{1,2}-\d{1,2}|\d{4}-\d{1,2}-\d{1,2})$",
    re.IGNORECASE,
)
TOP_LIKED_LABELS = {"top liked", "en çok beğenilen"}
PAID_LABELS = {"paid partnership", "ücretli ortaklık"}
HASHTAG_RE = re.compile(r"#([\wÀ-ɏ؀-ۿ]+)", re.UNICODE)
MENTION_RE = re.compile(r"@([A-Za-z0-9._]{2,24})")


@dataclass
class VideoHit:
    video_id: str
    url: str
    handle: str
    display_name: str = ""
    metric_text: str = ""
    metric_value: int | None = None
    top_liked: bool = False
    paid_partnership: bool = False
    caption: str = ""
    hashtags: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    date_label: str = ""
    created_at: str = ""
    search_term: str = ""


def metric_to_int(text: str) -> int | None:
    value = text.strip().upper().replace(",", ".")
    if not METRIC_RE.match(value):
        return None
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(value[-1], 1)
    number = float(value[:-1] if value[-1] in "KMB" else value)
    return int(round(number * mult))


def created_at_from_id(video_id: str) -> str:
    try:
        ts = int(video_id) >> 32
    except ValueError:
        return ""
    if ts < 1_400_000_000:  # before 2014: not a timestamp-bearing id
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def plain_text(line: str) -> str:
    return LINK_RE.sub(lambda m: m.group(1), line).strip()


def parse_text(raw: str, search_term: str = "") -> list[VideoHit]:
    lines = [ln.strip().replace(" ", " ") for ln in raw.splitlines()]
    lines = [ln for ln in lines if ln]
    hits: dict[str, VideoHit] = {}
    order: list[str] = []
    i = 0
    while i < len(lines):
        link = LINK_RE.fullmatch(lines[i])
        video = VIDEO_URL_RE.match(link.group(2)) if link else None
        if not video:
            i += 1
            continue

        handle, video_id = video.group(1), video.group(2)
        label = link.group(1).strip()
        hit = hits.get(video_id)
        if hit is None:
            hit = VideoHit(
                video_id=video_id,
                url=f"https://www.tiktok.com/@{handle}/video/{video_id}",
                handle=handle,
                created_at=created_at_from_id(video_id),
                search_term=search_term,
            )
            hits[video_id] = hit
            order.append(video_id)

        if label.lower() in TOP_LIKED_LABELS:
            hit.top_liked = True
            i += 1
            continue
        if metric_to_int(label) is not None:
            hit.metric_text = label
            hit.metric_value = metric_to_int(label)

        # Walk the card body: caption lines until the owner's profile link, then a date label.
        caption_parts: list[str] = []
        j = i + 1
        while j < len(lines) and j <= i + 8:
            line = lines[j]
            only_link = LINK_RE.fullmatch(line)
            if only_link and VIDEO_URL_RE.match(only_link.group(2)):
                break  # next card started without an owner line
            owner = PROFILE_URL_RE.match(only_link.group(2)) if only_link else None
            if owner and owner.group(1).lower() == handle.lower():  # a lone @mention is caption, not owner
                hit.display_name = only_link.group(1).strip()
                if j + 1 < len(lines) and DATE_LABEL_RE.match(lines[j + 1]):
                    hit.date_label = lines[j + 1]
                    j += 1
                j += 1
                break
            if line.lower() in PAID_LABELS:
                hit.paid_partnership = True
                j += 1
                continue
            if not only_link and j + 1 < len(lines) and DATE_LABEL_RE.match(lines[j + 1]) and caption_parts:
                # owner line without a profile link (e.g. invisible display name), then the date
                hit.display_name = line
                hit.date_label = lines[j + 1]
                j += 2
                break
            if DATE_LABEL_RE.match(line):
                hit.date_label = line  # owner line missing (e.g. invisible display name)
                j += 1
                break
            caption_parts.append(line)
            j += 1

        if caption_parts and not hit.caption:
            raw_caption = " ".join(caption_parts)
            hit.caption = plain_text(raw_caption)
            hit.hashtags = sorted({t.lower() for t in HASHTAG_RE.findall(hit.caption)})
            hit.mentions = sorted({m.lower() for m in MENTION_RE.findall(hit.caption)})
        i = j
    return [hits[v] for v in order]


def write_csv(hits: list[VideoHit], out) -> None:
    fields = list(asdict(hits[0]).keys()) if hits else list(VideoHit.__dataclass_fields__)
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    for hit in hits:
        row = asdict(hit)
        row["hashtags"] = " ".join(row["hashtags"])
        row["mentions"] = " ".join(row["mentions"])
        writer.writerow(row)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", nargs="?", help="Pasted text file (stdin if omitted)")
    parser.add_argument("--term", default="", help="Search term or tag the page was opened with")
    parser.add_argument("--out", help="CSV output path (stdout if omitted)")
    args = parser.parse_args()

    raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
    hits = parse_text(raw, args.term)
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as f:
            write_csv(hits, f)
    else:
        write_csv(hits, sys.stdout)

    with_caption = sum(1 for h in hits if h.caption)
    with_metric = sum(1 for h in hits if h.metric_value is not None)
    dates = sorted(h.created_at[:10] for h in hits if h.created_at)
    print(
        f"[parse] videos={len(hits)} with_metric={with_metric} with_caption={with_caption} "
        f"handles={len({h.handle for h in hits})} "
        f"dates={dates[0] if dates else '-'}..{dates[-1] if dates else '-'}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
