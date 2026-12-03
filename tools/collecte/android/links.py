"""Give tracked videos their TikTok id/URL and public counters via yt-dlp.

TikTok Studio cards carry no video id. For every creator handle in the store this runs
one `yt-dlp --flat-playlist -J https://www.tiktok.com/@handle` (recent N posts), which
lists for each post: id, URL, exact timestamp, description, views, likes, comments,
shares (repost_count), saves, duration and sound. Each tracked (handle, caption) is
matched to the best entry by caption similarity, checked against the approximate
posting time. Matched rows get tiktok_id/url/posted_at_exact, and every fetch adds a
`video_stats` observation, so views and shares can be followed over time.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

YTDLP = "yt-dlp"


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[^\w#@]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def caption_score(a: str, b: str) -> float:
    """Similarity of two captions. Studio text and yt-dlp's description can differ in
    truncation ("…more"), emoji and spacing, so compare normalized prefixes and tokens."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    short, long_ = sorted((na, nb), key=len)
    if len(short) >= 12 and long_.startswith(short):
        return 0.97
    wa = [t for t in na.split() if not t.startswith(("#", "@"))]
    wb = [t for t in nb.split() if not t.startswith(("#", "@"))]
    tags_a = {t for t in na.split() if t.startswith("#")}
    tags_b = {t for t in nb.split() if t.startswith("#")}
    tag_jacc = len(tags_a & tags_b) / max(len(tags_a | tags_b), 1)
    if not wa or not wb:
        # Hashtag-only caption: one creator reuses the same tags on many posts, so a
        # partial overlap means nothing. Only near-identical tag sets count.
        return 0.9 if tag_jacc >= 0.75 and bool(wa) == bool(wb) else 0.0
    words_a, words_b = " ".join(wa), " ".join(wb)
    ratio = SequenceMatcher(None, words_a[:200], words_b[:200]).ratio()
    w_jacc = len(set(wa) & set(wb)) / max(len(set(wa) | set(wb)), 1)
    return max(ratio, w_jacc)


def fetch_profile(handle: str, playlist_end: int, timeout: int = 120) -> tuple[list[dict], str]:
    cmd = [YTDLP, "--flat-playlist", "-J", "--no-warnings", "--playlist-end", str(playlist_end),
           f"https://www.tiktok.com/@{handle}"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], "timeout"
    if res.returncode != 0:
        err = (res.stderr.strip().splitlines() or ["error"])[-1]
        return [], err[:200]
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return [], "bad json"
    return [e for e in data.get("entries") or [] if e.get("id")], "ok"


def best_match(caption: str, posted_approx: str | None, entries: list[dict]) -> tuple[dict | None, float]:
    approx = None
    if posted_approx:
        try:
            approx = datetime.fromisoformat(posted_approx if "T" in posted_approx else posted_approx + "T12:00+00:00")
        except ValueError:
            approx = None
    best, best_score = None, 0.0
    for e in entries:
        score = caption_score(caption, e.get("description") or e.get("title") or "")
        if approx and e.get("timestamp"):
            ts = datetime.fromtimestamp(e["timestamp"], tz=timezone.utc)
            gap_days = abs((ts - approx).total_seconds()) / 86400
            if gap_days > 8:  # Studio's "Nd ago" labels are coarse, but not this coarse
                score -= 0.3
            elif gap_days < 1.5:
                score += 0.05
        if score > best_score:
            best, best_score = e, score
    return best, best_score


def assign(vids, entries: list[dict], min_score: float):
    """One-to-one matching: a creator's hashtag-only captions look alike, so every
    (video, entry) pair is scored and the best pairs are taken greedily, each side once.
    Already-linked videos keep their id. Yields (video, entry | None, score)."""
    by_id = {e["id"]: e for e in entries}
    taken: set[str] = set()
    result = {}
    for v in vids:
        if v["tiktok_id"] and v["tiktok_id"] in by_id:
            result[v["id"]] = (v, by_id[v["tiktok_id"]], 1.0)
            taken.add(v["tiktok_id"])
    pairs = []
    for v in vids:
        if v["id"] in result:
            continue
        for e in entries:
            if e["id"] in taken:
                continue
            _, score = best_match(v["caption"], v["posted_at_approx"], [e])
            if score >= min_score:
                pairs.append((score, v["id"], e["id"]))
    vid_by_id = {v["id"]: v for v in vids}
    for score, vid, eid in sorted(pairs, reverse=True):
        if vid in result or eid in taken:
            continue
        result[vid] = (vid_by_id[vid], by_id[eid], score)
        taken.add(eid)
    for v in vids:
        yield result.get(v["id"], (v, None, 0.0))


def link(con, handles: list[str] | None = None, playlist_end: int = 60, refresh_hours: float = 20,
         min_score: float = 0.7, pause: float = 1.5, log=print) -> dict:
    """Fetch each handle (not fetched in the last `refresh_hours`) and match its videos."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=refresh_hours)).isoformat(timespec="seconds")
    if handles is None:
        handles = [r[0] for r in con.execute(
            "SELECT DISTINCT v.handle FROM videos v WHERE NOT EXISTS ("
            " SELECT 1 FROM profile_fetches f WHERE f.handle = v.handle AND f.fetched_at >= ? AND f.status = 'ok')"
            " ORDER BY v.last_seen DESC", (cutoff,))]
    stats = {"handles": 0, "fetched": 0, "failed": 0, "matched": 0, "unmatched": 0}
    for i, handle in enumerate(handles):
        stats["handles"] += 1
        entries, status = fetch_profile(handle, playlist_end)
        seen = datetime.now(timezone.utc).isoformat(timespec="seconds")
        con.execute(
            "INSERT INTO profile_fetches (handle, fetched_at, status, n_entries) VALUES (?, ?, ?, ?)",
            (handle, seen, status, len(entries)),
        )
        if status != "ok":
            stats["failed"] += 1
            log(f"  @{handle}: {status}")
            con.commit()
            time.sleep(pause)
            continue
        stats["fetched"] += 1
        vids = con.execute(
            "SELECT id, caption, posted_at_approx, tiktok_id FROM videos WHERE handle = ?", (handle,)
        ).fetchall()
        matched_here = 0
        for v, entry, score in assign(vids, entries, min_score):
            if entry is None:
                stats["unmatched"] += 1
                continue
            matched_here += 1
            ts = entry.get("timestamp")
            exact = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds") if ts else None
            con.execute(
                "UPDATE videos SET tiktok_id = ?, url = ?, posted_at_exact = ?, duration = ?, sound = ?, match_score = ?"
                " WHERE id = ?",
                (entry["id"], entry.get("url") or f"https://www.tiktok.com/@{handle}/video/{entry['id']}",
                 exact, entry.get("duration"), entry.get("track"), round(score, 3), v["id"]),
            )
            if exact:
                con.execute(
                    "UPDATE videos SET posted_at_approx = ?, posted_precision = -1 WHERE id = ?", (exact, v["id"])
                )
            con.execute(
                "INSERT OR REPLACE INTO video_stats (video_id, seen_at, source, views, likes, comments, shares, saves)"
                " VALUES (?, ?, 'ytdlp', ?, ?, ?, ?, ?)",
                (v["id"], seen, entry.get("view_count"), entry.get("like_count"), entry.get("comment_count"),
                 entry.get("repost_count"), entry.get("save_count")),
            )
        stats["matched"] += matched_here
        con.commit()
        log(f"  [{i + 1}/{len(handles)}] @{handle}: {len(entries)} posts, {matched_here}/{len(vids)} matched")
        time.sleep(pause)
    return stats


if __name__ == "__main__":
    print("use: track.py links", file=sys.stderr)
