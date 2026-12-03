"""YouTube Shorts for a search term: which Shorts surface, how fresh they are, and how
their views grow between runs.

Sources, per term (about 20 requests, ~20-30 s):

1. Shorts search: YouTube's own web search endpoint (`youtubei/v1/search`, the same
   InnerTube call yt-dlp makes) with the "Type: Shorts" filter, first SEARCH_PAGES pages
   (~25-30 Shorts each). Each result carries id, title, rounded views ("2.9 million") and
   usually a relative age ("2 weeks ago"). yt-dlp 2026.11.23 cannot be used here: it does
   not parse the Shorts grid of search results (0 entries) and keeps paging to the end.
   YouTube returns nothing when the Shorts filter is combined with an upload-date
   filter, and "Recently uploaded" drops the Shorts filter, so freshness comes from the
   per-result age instead.
2. Hashtag feed: `yt-dlp --flat-playlist -J https://www.youtube.com/hashtag/<tag>/shorts`
   (term with spaces removed). Popular rather than recent; id, title, rounded views.
   Optional: a failure is recorded in yt_fetches and the run goes on.
3. Watch data for the top ENRICH_LIMIT Shorts (recent first): `youtubei/v1/next`, which
   gives the exact view count, exact likes, the upload date, comment count (rounded) and
   the channel. yt-dlp's per-video extraction is not used: without cookies YouTube
   answers "Sign in to confirm you're not a bot" for the player call.

No login, cookies or API key. Rows: yt_videos (one per video id), yt_sightings (video
seen for a term in a run), yt_video_stats (views/likes per video per run, so growth can
be followed), yt_fetches (status of each source per run).

    uv run --python 3.12 --no-project python youtube.py "dubai chocolate" --db /tmp/yt.db
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

YTDLP = "yt-dlp"

SEARCH_PAGES = 3            # ~25-30 Shorts per page
ENRICH_LIMIT = 15           # `next` calls per term, split as:
RECENT_SLOTS = 6            #   newest search hits (≤30 days, by rank)
FOLLOW_SLOTS = 5            #   Shorts with earlier exact counts (keeps growth series going)
TOP_SLOTS = 4               #   most viewed; leftover budget goes to the same lists in order
HASHTAG_LIMIT = 60
PAUSE = 0.4                 # seconds between YouTube requests
REGION = "US"               # gl: whose search results; hl stays "en" so ages/dates parse
CLIENT_VERSION = "2.20260708.00.00"
SHORTS_FILTER = "EgIQCQ=="  # search filter "Type: Shorts"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_videos (
    video_id         TEXT PRIMARY KEY,
    url              TEXT NOT NULL,         -- https://www.youtube.com/shorts/<id>
    title            TEXT,
    channel          TEXT,
    channel_id       TEXT,                  -- UC...
    channel_handle   TEXT,                  -- @handle
    channel_subs     INTEGER,               -- rounded by YouTube ("12.4M")
    posted_at        TEXT,                  -- ISO date or datetime (UTC)
    posted_precision TEXT,                  -- date | hour | day | week | month | year (age labels are approximate)
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    first_run_id     INTEGER REFERENCES runs(id),
    last_run_id      INTEGER REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS yt_sightings (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    video_id    TEXT NOT NULL REFERENCES yt_videos(video_id),
    term        TEXT NOT NULL,
    source      TEXT NOT NULL,              -- search | hashtag
    position    INTEGER NOT NULL,           -- rank in that result list
    age_label   TEXT,                       -- "3 days ago" (search only)
    views       INTEGER,                    -- rounded, as listed
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, video_id, source)
);
CREATE INDEX IF NOT EXISTS yt_sightings_term ON yt_sightings(term, video_id);
CREATE TABLE IF NOT EXISTS yt_video_stats (
    video_id    TEXT NOT NULL REFERENCES yt_videos(video_id),
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    seen_at     TEXT NOT NULL,
    source      TEXT NOT NULL,              -- next (watch data) | search | hashtag
    views       INTEGER,
    views_exact INTEGER NOT NULL,           -- 1 = exact count (next), 0 = rounded listing
    likes       INTEGER,                    -- exact when from next
    comments    INTEGER,                    -- rounded ("1.3K")
    PRIMARY KEY (video_id, run_id)
);
CREATE TABLE IF NOT EXISTS yt_fetches (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    source      TEXT NOT NULL,              -- search | hashtag | next
    seen_at     TEXT NOT NULL,
    status      TEXT NOT NULL,              -- ok | error text
    n_entries   INTEGER,
    PRIMARY KEY (run_id, source)
);
"""


# ---------------------------------------------------------------- parsing helpers
_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
COUNT_RE = re.compile(r"([\d][\d,.]*)\s*(thousand|million|billion|[kmb])?\b", re.I)
AGO_RE = re.compile(r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago", re.I)
DATE_RE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})")
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
UNIT = {"second": timedelta(seconds=1), "minute": timedelta(minutes=1), "hour": timedelta(hours=1),
        "day": timedelta(days=1), "week": timedelta(weeks=1), "month": timedelta(days=30),
        "year": timedelta(days=365)}
# "Title, 2.9 million views, 2 weeks ago - play Short"; the title may contain commas.
LOCKUP_RE = re.compile(
    r"^(?P<title>.*?),\s+(?P<views>No|[\d][\d,.]*(?:\s*(?:thousand|million|billion|[KMB]))?)\s+views?"
    r"(?:,\s+(?P<age>[^,]*?ago))?\s+-\s+play Short$", re.S)


def parse_count(text: str | None) -> int | None:
    """'1,234 views' -> 1234, '2.9 million' -> 2900000, '266K' -> 266000, 'No views' -> 0."""
    if not text:
        return None
    if re.match(r"\s*no\b", text, re.I):
        return 0
    m = COUNT_RE.search(text)
    if not m:
        return None
    num, suffix = m.group(1), (m.group(2) or "").lower()
    if suffix:
        return int(round(float(num.replace(",", "")) * _MULT[suffix]))
    return int(num.replace(",", "").replace(".", ""))


def parse_posted(text: str | None, seen: datetime) -> tuple[str | None, str | None]:
    """An age label or a date line -> (ISO posted_at, precision)."""
    if not text:
        return None, None
    m = DATE_RE.search(text)
    if m:
        d = datetime(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
        return d.date().isoformat(), "date"
    m = AGO_RE.search(text)
    if m:
        unit = m.group(2).lower()
        when = seen - int(m.group(1)) * UNIT[unit]
        prec = "hour" if unit in ("second", "minute", "hour") else unit
        return when.isoformat(timespec="seconds"), prec
    return None, None


def find(obj, key: str, out: list | None = None) -> list:
    """Every value stored under `key` anywhere in a JSON tree."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                out.append(v)
            find(v, key, out)
    elif isinstance(obj, list):
        for x in obj:
            find(x, key, out)
    return out


def text_of(node) -> str:
    if not isinstance(node, dict):
        return ""
    if "simpleText" in node:
        return node["simpleText"]
    if "content" in node and isinstance(node["content"], str):
        return node["content"]
    return "".join(r.get("text", "") for r in node.get("runs") or [])


# ---------------------------------------------------------------- network
def innertube(endpoint: str, body: dict, timeout: int = 20) -> dict:
    payload = {"context": {"client": {"clientName": "WEB", "clientVersion": CLIENT_VERSION,
                                      "hl": "en", "gl": REGION}}, **body}
    req = urllib.request.Request(
        f"https://www.youtube.com/youtubei/v1/{endpoint}?prettyPrint=false",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA, "Origin": "https://www.youtube.com",
                 "X-YouTube-Client-Name": "1", "X-YouTube-Client-Version": CLIENT_VERSION},
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            if attempt == 0 and (e.code == 429 or e.code >= 500):
                time.sleep(5)
                continue
            raise RuntimeError(f"youtube {endpoint}: HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 0:
                time.sleep(3)
                continue
            raise RuntimeError(f"youtube {endpoint}: {e}") from e
    raise RuntimeError(f"youtube {endpoint}: failed")


def parse_lockup(vm: dict) -> dict | None:
    vid = (((vm.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint") or {}).get("videoId")
    if not vid:
        m = re.match(r"shorts-shelf-item-(.+)", vm.get("entityId") or "")
        vid = m.group(1) if m else None
    if not vid:
        return None
    acc = vm.get("accessibilityText") or ""
    m = LOCKUP_RE.match(acc.strip())
    overlay = vm.get("overlayMetadata") or {}
    title = (m.group("title") if m else None) or text_of(overlay.get("primaryText")) or None
    views = parse_count(m.group("views")) if m else parse_count(text_of(overlay.get("secondaryText")))
    return {"id": vid, "title": title, "views": views, "age": m.group("age") if m else None}


def search_shorts(term: str, pages: int = SEARCH_PAGES) -> list[dict]:
    """Shorts-filtered search, `pages` pages, in rank order, de-duplicated."""
    out, ids = [], set()
    data = innertube("search", {"query": term, "params": SHORTS_FILTER})
    results = data.get("contents")
    for page in range(pages):
        for vm in find(results, "shortsLockupViewModel"):
            item = parse_lockup(vm)
            if item and item["id"] not in ids:
                ids.add(item["id"])
                out.append(item)
        tokens = [t for c in find(results, "continuationItemRenderer")
                  for t in find(c, "token")]
        if page + 1 >= pages or not tokens:
            break
        time.sleep(PAUSE)
        data = innertube("search", {"continuation": tokens[0]})
        results = data.get("onResponseReceivedCommands")
    return out


def hashtag_tag(term: str) -> str:
    return re.sub(r"[^\w]", "", term.lower())


def hashtag_shorts(term: str, limit: int = HASHTAG_LIMIT, timeout: int = 60) -> tuple[list[dict], str]:
    tag = hashtag_tag(term)
    if not tag:
        return [], "no tag"
    cmd = [YTDLP, "--flat-playlist", "-J", "--no-warnings", "--playlist-end", str(limit),
           f"https://www.youtube.com/hashtag/{tag}/shorts"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return [], "yt-dlp not found"
    except subprocess.TimeoutExpired:
        return [], "timeout"
    if res.returncode != 0:
        err = (res.stderr.strip().splitlines() or ["error"])[-1]
        return [], err[:200]
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return [], "bad json"
    out = []
    for e in data.get("entries") or []:
        if not e.get("id"):
            continue
        out.append({"id": e["id"], "title": e.get("title") or None, "views": e.get("view_count"), "age": None})
    return out, "ok"


def watch_data(video_id: str, seen: datetime) -> dict:
    """Exact views/likes, upload date, comments and channel from the watch-next data."""
    d = innertube("next", {"videoId": video_id})
    out: dict = {}
    prim = (find(d, "videoPrimaryInfoRenderer") or [{}])[0]
    out["title"] = text_of(prim.get("title")) or None
    vc = find(prim, "videoViewCountRenderer")
    if vc:
        out["views"] = parse_count(text_of(vc[0].get("viewCount")) or text_of(vc[0].get("shortViewCount")))
    date_line = text_of(prim.get("dateText")) or text_of(prim.get("relativeDateText"))
    out["posted_at"], out["precision"] = parse_posted(date_line, seen)
    like_vm = find(d, "segmentedLikeDislikeButtonViewModel")
    if like_vm:
        blob = json.dumps(like_vm[0])
        m = re.search(r"along with ([\d,]+) other", blob)
        if m:
            out["likes"] = int(m.group(1).replace(",", ""))
        else:
            titles = [t for t in find(find(like_vm[0], "likeButtonViewModel"), "title") if isinstance(t, str)]
            out["likes"] = next((parse_count(t) for t in titles if re.search(r"\d", t)), None)
    for panel in find(d, "engagementPanelSectionListRenderer"):
        if panel.get("panelIdentifier") == "engagement-panel-comments-section":
            info = find(panel.get("header"), "contextualInfo")
            if info:
                out["comments"] = parse_count(text_of(info[0]))
            break
    owner = (find(d, "videoOwnerRenderer") or [{}])[0]
    if owner:
        out["channel"] = text_of(owner.get("title")) or None
        be = (owner.get("navigationEndpoint") or {}).get("browseEndpoint") or {}
        out["channel_id"] = be.get("browseId")
        base = be.get("canonicalBaseUrl") or ""
        out["channel_handle"] = base.lstrip("/") if base.startswith("/@") else None
        out["channel_subs"] = parse_count(text_of(owner.get("subscriberCountText")))
    if out.get("views") is None and not out.get("posted_at"):
        raise RuntimeError((d.get("playabilityStatus") or {}).get("reason") or "no watch data")
    return out


# ---------------------------------------------------------------- store
def ensure_schema(con: sqlite3.Connection) -> None:
    """Create the yt_ tables if the caller has not run SCHEMA yet. Skipped when they exist,
    because executescript() commits whatever transaction the caller has open."""
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'yt_%'")}
    if not {"yt_videos", "yt_sightings", "yt_video_stats", "yt_fetches"} <= have:
        con.executescript(SCHEMA)


def _upsert_video(con, item: dict, run_id: int, seen_at: str, posted: tuple[str | None, str | None]) -> bool:
    vid = item["id"]
    row = con.execute("SELECT posted_precision FROM yt_videos WHERE video_id = ?", (vid,)).fetchone()
    if row is None:
        con.execute(
            "INSERT INTO yt_videos (video_id, url, title, posted_at, posted_precision, first_seen, last_seen,"
            " first_run_id, last_run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (vid, f"https://www.youtube.com/shorts/{vid}", item.get("title"), posted[0], posted[1],
             seen_at, seen_at, run_id, run_id),
        )
        return True
    con.execute(
        "UPDATE yt_videos SET title = COALESCE(?, title), last_seen = ?, last_run_id = ? WHERE video_id = ?",
        (item.get("title"), seen_at, run_id, vid),
    )
    # A fresher age label is as good as an old one; an upload date is better than both.
    if posted[0] and row[0] != "date":
        con.execute("UPDATE yt_videos SET posted_at = ?, posted_precision = ? WHERE video_id = ?",
                    (posted[0], posted[1], vid))
    return False


def _enrich_order(con, term: str, search: list[dict], tagged: list[dict], seen: datetime) -> list[str]:
    """Video ids in enrichment priority; the caller takes the first ENRICH_LIMIT.
    Recent search hits, Shorts already followed with exact counts for this term (so
    their growth can be measured) and the most viewed each get a share."""
    recent = []
    for it in search:
        posted, _ = parse_posted(it.get("age"), seen)
        if posted and seen - datetime.fromisoformat(posted) <= timedelta(days=30):
            recent.append(it["id"])
    followed = {r[0] for r in con.execute(
        "SELECT DISTINCT st.video_id FROM yt_video_stats st JOIN yt_sightings s ON s.video_id = st.video_id"
        " WHERE s.term = ? AND st.views_exact = 1", (term,))}
    kept = [it["id"] for it in search + tagged if it["id"] in followed]
    top = [it["id"] for it in sorted(search + tagged, key=lambda it: it.get("views") or 0, reverse=True)]
    order = recent[:RECENT_SLOTS] + kept[:FOLLOW_SLOTS] + top[:TOP_SLOTS] + recent + kept + top
    seen_ids, out = set(), []
    for v in order:
        if v not in seen_ids:
            seen_ids.add(v)
            out.append(v)
    return out


def collect(con: sqlite3.Connection, term: str, run_id: int, seen_at: str) -> dict:
    """Fetch Shorts for `term`, store videos/sightings/stats under `run_id`, commit.
    Raises if the Shorts search itself fails; the hashtag feed and per-video watch data
    are best effort (failures are counted and recorded in yt_fetches)."""
    ensure_schema(con)
    seen = datetime.fromisoformat(seen_at)
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)

    search = search_shorts(term)
    if not search:
        raise RuntimeError(f"youtube search returned no Shorts for {term!r} (layout change or block?)")
    tagged, tag_status = hashtag_shorts(term)

    enriched: dict[str, dict] = {}
    errors: list[str] = []
    for vid in _enrich_order(con, term, search, tagged, seen)[:ENRICH_LIMIT]:
        time.sleep(PAUSE)
        try:
            enriched[vid] = watch_data(vid, seen)
        except Exception as e:  # one bad video must not sink the term
            errors.append(f"{vid}: {e}")
    if errors and not enriched:
        next_status = f"error: {errors[0][:180]}"
    elif errors:
        next_status = f"ok ({len(errors)} failed)"
    else:
        next_status = "ok"

    new = 0
    listed: dict[str, dict] = {}
    for source, items in (("search", search), ("hashtag", tagged)):
        for pos, it in enumerate(items, 1):
            posted = parse_posted(it.get("age"), seen) if source == "search" else (None, None)
            if it["id"] not in listed:
                new += _upsert_video(con, it, run_id, seen_at, posted)
                listed[it["id"]] = it
            elif posted[0]:
                _upsert_video(con, it, run_id, seen_at, posted)
            con.execute(
                "INSERT OR REPLACE INTO yt_sightings (run_id, video_id, term, source, position, age_label, views,"
                " seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, it["id"], term, source, pos, it.get("age"), it.get("views"), seen_at),
            )
    for vid, it in listed.items():
        w = enriched.get(vid)
        if w:
            con.execute(
                "UPDATE yt_videos SET title = COALESCE(?, title), channel = COALESCE(?, channel),"
                " channel_id = COALESCE(?, channel_id), channel_handle = COALESCE(?, channel_handle),"
                " channel_subs = COALESCE(?, channel_subs) WHERE video_id = ?",
                (w.get("title"), w.get("channel"), w.get("channel_id"), w.get("channel_handle"),
                 w.get("channel_subs"), vid),
            )
            if w.get("posted_at"):
                con.execute("UPDATE yt_videos SET posted_at = ?, posted_precision = ? WHERE video_id = ?",
                            (w["posted_at"], w["precision"], vid))
            con.execute(
                "INSERT OR REPLACE INTO yt_video_stats (video_id, run_id, seen_at, source, views, views_exact,"
                " likes, comments) VALUES (?, ?, ?, 'next', ?, ?, ?, ?)",
                (vid, run_id, seen_at, w.get("views"), int(w.get("views") is not None), w.get("likes"),
                 w.get("comments")),
            )
        elif it.get("views") is not None:
            src = "search" if any(s["id"] == vid for s in search) else "hashtag"
            con.execute(
                "INSERT OR REPLACE INTO yt_video_stats (video_id, run_id, seen_at, source, views, views_exact,"
                " likes, comments) VALUES (?, ?, ?, ?, ?, 0, NULL, NULL)",
                (vid, run_id, seen_at, src, it["views"]),
            )
    for source, status, n in (("search", "ok", len(search)), ("hashtag", tag_status, len(tagged)),
                              ("next", next_status, len(enriched))):
        con.execute(
            "INSERT OR REPLACE INTO yt_fetches (run_id, term, source, seen_at, status, n_entries)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, term, source, seen_at, status, n),
        )
    con.commit()

    ages = []
    for (posted_at,) in con.execute(
            "SELECT v.posted_at FROM yt_sightings s JOIN yt_videos v ON v.video_id = s.video_id"
            " WHERE s.run_id = ? AND s.term = ? AND s.source = 'search' AND v.posted_at IS NOT NULL",
            (run_id, term)):
        p = datetime.fromisoformat(posted_at)
        ages.append((seen - (p if p.tzinfo else p.replace(tzinfo=timezone.utc))).total_seconds() / 86400)
    return {
        "status": "ok" if tag_status == "ok" and not errors else "partial",
        "videos": len(listed),
        "new": new,
        "search": len(search),
        "hashtag": len(tagged),
        "hashtag_status": tag_status,
        "recent_7d": sum(a <= 7 for a in ages),
        "recent_30d": sum(a <= 30 for a in ages),
        "enriched": len(enriched),
        "enrich_failed": len(errors),
    }


# ---------------------------------------------------------------- report
def _fmt_age(posted_at: str | None, now: datetime) -> str:
    if not posted_at:
        return "?"
    p = datetime.fromisoformat(posted_at)
    if p.tzinfo is None:
        p = p.replace(tzinfo=timezone.utc)
    days = (now - p).total_seconds() / 86400
    return f"{days * 24:.0f}h" if days < 1 else f"{days:.0f}d"


def report(con: sqlite3.Connection, term: str) -> list[str]:
    """Report lines for one term (indented like track.py's print_extras)."""
    ensure_schema(con)
    last = con.execute(
        "SELECT run_id, seen_at FROM yt_sightings WHERE term = ? ORDER BY seen_at DESC, run_id DESC LIMIT 1", (term,)
    ).fetchone()
    if not last:
        return []
    last_run, last_seen = last[0], last[1]
    now = datetime.fromisoformat(last_seen)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    lines = []

    n_total = con.execute("SELECT COUNT(DISTINCT video_id) FROM yt_sightings WHERE term = ?", (term,)).fetchone()[0]
    n_runs = con.execute("SELECT COUNT(DISTINCT run_id) FROM yt_sightings WHERE term = ?", (term,)).fetchone()[0]
    per_source = dict(con.execute(
        "SELECT source, COUNT(*) FROM yt_sightings WHERE term = ? AND run_id = ? GROUP BY source", (term, last_run)
    ).fetchall())
    tag = hashtag_tag(term)
    lines.append(
        f"   youtube shorts: {per_source.get('search', 0)} in search, {per_source.get('hashtag', 0)} on #{tag}"
        f" (latest run {last_seen[:16]}); {n_total} tracked over {n_runs} run(s)"
    )

    # Freshness of the latest search results.
    rows = con.execute(
        "SELECT v.posted_at FROM yt_sightings s JOIN yt_videos v ON v.video_id = s.video_id"
        " WHERE s.term = ? AND s.run_id = ? AND s.source = 'search'", (term, last_run)
    ).fetchall()
    ages = []
    for r in rows:
        if r[0]:
            p = datetime.fromisoformat(r[0])
            p = p.replace(tzinfo=timezone.utc) if p.tzinfo is None else p
            ages.append((now - p).total_seconds() / 86400)
    if ages:
        ages.sort()
        lines.append(
            f"   search freshness: {sum(a <= 1 for a in ages)} ≤24h, {sum(a <= 7 for a in ages)} ≤7d,"
            f" {sum(a <= 30 for a in ages)} ≤30d of {len(rows)}; median age {ages[len(ages) // 2]:.0f}d"
        )

    # Latest observation per video seen for this term (an exact count beats a newer rounded one).
    latest = con.execute(
        """SELECT v.video_id, v.url, v.channel, v.channel_handle, v.posted_at, st.views, st.views_exact,
                  st.likes, st.comments
           FROM yt_videos v JOIN yt_video_stats st ON st.video_id = v.video_id
           WHERE v.video_id IN (SELECT DISTINCT video_id FROM yt_sightings WHERE term = ?)
             AND st.run_id = (SELECT s2.run_id FROM yt_video_stats s2 WHERE s2.video_id = v.video_id
                              ORDER BY s2.views_exact DESC, s2.seen_at DESC LIMIT 1)""",
        (term,),
    ).fetchall()
    if latest:
        views = sorted(r[5] or 0 for r in latest)
        exact = [r for r in latest if r[6]]
        line = (f"   views: median {views[len(views) // 2]:,}, total {sum(views):,} over {len(latest)} Shorts"
                f" ({len(exact)} exact, rest rounded)")
        rates = sorted(r[7] / r[5] for r in exact if r[7] is not None and r[5])
        if rates:
            line += f"; median likes/views {rates[len(rates) // 2]:.1%}"
        lines.append(line)

    # Growth: first vs last exact observation, at least 6 h apart.
    obs = con.execute(
        """SELECT st.video_id, st.seen_at, st.views FROM yt_video_stats st
           WHERE st.views_exact = 1 AND st.views IS NOT NULL
             AND st.video_id IN (SELECT DISTINCT video_id FROM yt_sightings WHERE term = ?)
           ORDER BY st.video_id, st.seen_at""",
        (term,),
    ).fetchall()
    series: dict[str, list] = {}
    for vid, t, v in obs:
        series.setdefault(vid, []).append((t, v))
    growth = []
    for vid, pts in series.items():
        (t0, v0), (t1, v1) = pts[0], pts[-1]
        hours = (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() / 3600
        if hours >= 6:
            growth.append(((v1 - v0) / hours * 24, vid))
    if growth:
        growth.sort()
        total = sum(g for g, _ in growth)
        lines.append(f"   view growth: median {growth[len(growth) // 2][0]:,.0f} views/day,"
                     f" total {total:,.0f} views/day over {len(growth)} Shorts")
        urls = dict((r[0], r[1]) for r in latest)
        for g, vid in sorted(growth, reverse=True)[:3]:
            lines.append(f"     {g:>+12,.0f} views/day  {urls.get(vid, 'https://www.youtube.com/shorts/' + vid)}")

    def row_line(r) -> str:
        who = f"@{r[3].lstrip('@')}" if r[3] else (r[2] or "")
        likes = f"{r[7]:>9,} likes" if r[7] is not None else " " * 15
        return f"     {r[5] or 0:>12,} views {likes}  {_fmt_age(r[4], now):>5}  {r[1]}  {who}".rstrip()

    if latest:
        lines.append("   top Shorts by views:")
        lines += [row_line(r) for r in sorted(latest, key=lambda r: r[5] or 0, reverse=True)[:3]]
        fresh = []
        for r in latest:
            if r[4]:
                p = datetime.fromisoformat(r[4])
                p = p.replace(tzinfo=timezone.utc) if p.tzinfo is None else p
                if (now - p).days <= 7:
                    fresh.append(r)
        if fresh:
            lines.append("   top fresh Shorts (≤7d):")
            lines += [row_line(r) for r in sorted(fresh, key=lambda r: r[5] or 0, reverse=True)[:3]]

    bad = con.execute(
        "SELECT source, status FROM yt_fetches WHERE run_id = ? AND term = ? AND status != 'ok'", (last_run, term)
    ).fetchall()
    if bad:
        lines.append("   youtube fetch issues: " + "; ".join(f"{s}: {st}" for s, st in bad))
    return lines


# ---------------------------------------------------------------- manual run
if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Collect YouTube Shorts for terms into a scratch SQLite DB.")
    ap.add_argument("terms", nargs="+")
    ap.add_argument("--db", required=True)
    ap.add_argument("--run-id", type=int, default=None, help="default: one new id per term")
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args()
    db = sqlite3.connect(args.db)
    ensure_schema(db)
    for term in args.terms:
        if not args.report_only:
            rid = args.run_id or (db.execute(
                "SELECT COALESCE(MAX(run_id), 0) + 1 FROM yt_fetches").fetchone()[0])
            t0 = time.time()
            summary = collect(db, term, rid, datetime.now(timezone.utc).isoformat(timespec="seconds"))
            print(f"{term}: {summary} in {time.time() - t0:.1f}s", file=sys.stderr)
        print(f"\n== {term}")
        print("\n".join(report(db, term)))
