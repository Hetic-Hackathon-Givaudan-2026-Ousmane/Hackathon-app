#!/usr/bin/env python3
"""Track a list of search terms on TikTok Studio over time.

Terms live in a SQLite store (data/tracker.db). Each `run` searches every active
term on the Top and Videos tabs (studio_grid.collect), records which videos were
seen, and keeps one sighting per (run, video) so like counts can be followed across
days. `report` turns that into a per-term daily series.

    uv run --python 3.12 --no-project python track.py add "dubai chocolate" "pistachio cream"
    uv run --python 3.12 --no-project python track.py list
    uv run --python 3.12 --no-project python track.py run              # daily: past 24h
    uv run --python 3.12 --no-project python track.py report --days 14
    uv run --python 3.12 --no-project python track.py remove "pistachio cream"

A term that has never been collected is backfilled with --backfill (default: this
week) on its first run, then follows the --date window (default: past 24 hours).
How terms are chosen is out of scope here; anything can call `add`.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import importlib
import json
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import details
import extras
import links
import studio_grid as sg

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DB_PATH = DATA / "tracker.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS terms (
    term        TEXT PRIMARY KEY,
    added_at    TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY,
    batch       TEXT NOT NULL,              -- one `track.py run` invocation
    term        TEXT NOT NULL,
    tab         TEXT NOT NULL,
    date_filter TEXT NOT NULL,
    region      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    n_cards     INTEGER,
    n_new       INTEGER,                    -- videos never seen before (any term)
    status      TEXT NOT NULL,              -- ok | error
    error       TEXT,
    related     TEXT                        -- JSON list of "related searches"
);
CREATE TABLE IF NOT EXISTS videos (
    id                INTEGER PRIMARY KEY,
    handle            TEXT NOT NULL,        -- lower-cased
    caption           TEXT NOT NULL,
    hashtags          TEXT NOT NULL,        -- space separated, lower-cased
    posted_at_approx  TEXT,
    posted_precision  INTEGER,              -- 0 = s/m/h label, 1 = days, 2 = weeks, 3 = date
    first_seen        TEXT NOT NULL,
    last_seen         TEXT NOT NULL,
    UNIQUE (handle, caption)
);
CREATE TABLE IF NOT EXISTS sightings (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    video_id    INTEGER NOT NULL REFERENCES videos(id),
    term        TEXT NOT NULL,
    tab         TEXT NOT NULL,
    position    INTEGER NOT NULL,           -- rank in that result list
    date_label  TEXT,
    likes       INTEGER,
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, video_id)
);
CREATE INDEX IF NOT EXISTS sightings_term ON sightings(term, video_id);
-- extras.py: one row per term per run (runs.tab = 'extras')
CREATE TABLE IF NOT EXISTS insights (
    run_id      INTEGER PRIMARY KEY REFERENCES runs(id),
    term        TEXT NOT NULL,
    seen_at     TEXT NOT NULL,
    popularity  INTEGER,                    -- 0-100, AI Creation Insights panel
    saturation  INTEGER,                    -- 0-100
    badge       TEXT,                       -- e.g. "Hot"
    subtopics   TEXT,                       -- JSON [{"label", "pct"}]
    screenshot  TEXT
);
CREATE TABLE IF NOT EXISTS hashtag_stats (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    hashtag     TEXT NOT NULL,
    posts       INTEGER,                    -- total posts, rounded by TikTok ("899.4K")
    posts_text  TEXT,
    position    INTEGER NOT NULL,
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, hashtag)
);
-- details.py: opened videos (runs.tab = 'details')
CREATE TABLE IF NOT EXISTS video_details (
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    video_id      INTEGER NOT NULL REFERENCES videos(id),
    term          TEXT NOT NULL,
    seen_at       TEXT NOT NULL,
    views         INTEGER,                  -- Insights sheet (OCR, rounded: "721.3K")
    likes         INTEGER,
    comments      INTEGER,
    saves         INTEGER,                  -- exact from the detail page when shown
    shares        INTEGER,                  -- usually hidden in Studio
    sound         TEXT,
    creator_name  TEXT,
    posted_date   TEXT,
    note          TEXT,                     -- Insights key-metric sentence
    comment_words TEXT,                     -- JSON [{"word", "count"}]
    PRIMARY KEY (run_id, video_id)
);
CREATE TABLE IF NOT EXISTS creators (
    handle        TEXT PRIMARY KEY,         -- lower-cased
    name          TEXT,
    followers     INTEGER,
    creator_likes INTEGER,
    seen_at       TEXT NOT NULL
);
-- links.py (yt-dlp profile listings)
CREATE TABLE IF NOT EXISTS profile_fetches (
    handle      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    status      TEXT NOT NULL,              -- ok | error text
    n_entries   INTEGER,
    PRIMARY KEY (handle, fetched_at)
);
CREATE TABLE IF NOT EXISTS video_stats (
    video_id    INTEGER NOT NULL REFERENCES videos(id),
    seen_at     TEXT NOT NULL,
    source      TEXT NOT NULL,              -- ytdlp
    views       INTEGER,
    likes       INTEGER,
    comments    INTEGER,
    shares      INTEGER,
    saves       INTEGER,
    PRIMARY KEY (video_id, seen_at)
);
CREATE TABLE IF NOT EXISTS related_searches (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    query       TEXT NOT NULL,
    position    INTEGER NOT NULL,
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, query)
);
"""

# Added to `videos` by links.py matching (migrated in connect()).
VIDEO_LINK_COLUMNS = [
    ("tiktok_id", "TEXT"),
    ("url", "TEXT"),
    ("posted_at_exact", "TEXT"),
    ("duration", "INTEGER"),
    ("sound", "TEXT"),
    ("match_score", "REAL"),
]


# ---------------------------------------------------------------- store
def connect() -> sqlite3.Connection:
    DATA.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    have = {r["name"] for r in con.execute("PRAGMA table_info(videos)")}
    for col, typ in VIDEO_LINK_COLUMNS:
        if col not in have:
            con.execute(f"ALTER TABLE videos ADD COLUMN {col} {typ}")
    con.commit()
    return con


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def precision(label: str) -> int:
    m = sg.AGO_RE.match(label.strip())
    if m:
        return {"s": 0, "m": 0, "h": 0, "d": 1, "w": 2}[m.group(2).lower()]
    return 3 if label else 9


def upsert_video(con: sqlite3.Connection, card: sg.Card) -> tuple[int, bool]:
    handle = card.handle.lower()
    prec = precision(card.date_label)
    row = con.execute(
        "SELECT id, posted_precision FROM videos WHERE handle = ? AND caption = ?", (handle, card.caption)
    ).fetchone()
    if row is None:
        cur = con.execute(
            "INSERT INTO videos (handle, caption, hashtags, posted_at_approx, posted_precision, first_seen, last_seen)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (handle, card.caption, " ".join(card.hashtags), card.posted_at_approx or None, prec, card.seen_at, card.seen_at),
        )
        return cur.lastrowid, True
    con.execute("UPDATE videos SET last_seen = ? WHERE id = ?", (card.seen_at, row["id"]))
    if card.posted_at_approx and prec < (row["posted_precision"] if row["posted_precision"] is not None else 9):
        con.execute(
            "UPDATE videos SET posted_at_approx = ?, posted_precision = ? WHERE id = ?",
            (card.posted_at_approx, prec, row["id"]),
        )
    return row["id"], False


# ---------------------------------------------------------------- commands
def cmd_add(con, args) -> int:
    for term in args.terms:
        term = " ".join(term.split())
        con.execute(
            "INSERT INTO terms (term, added_at, active) VALUES (?, ?, 1)"
            " ON CONFLICT(term) DO UPDATE SET active = 1",
            (term, now_iso()),
        )
        print(f"tracking {term!r}")
    con.commit()
    return 0


def cmd_remove(con, args) -> int:
    for term in args.terms:
        n = con.execute("UPDATE terms SET active = 0 WHERE term = ?", (term,)).rowcount
        print(f"{'paused' if n else 'not tracked'}: {term!r} (history kept)")
    con.commit()
    return 0


def cmd_list(con, args) -> int:
    rows = con.execute(
        """SELECT t.term, t.active, t.added_at,
                  (SELECT MAX(finished_at) FROM runs r WHERE r.term = t.term AND r.status = 'ok') AS last_ok,
                  (SELECT COUNT(DISTINCT video_id) FROM sightings s WHERE s.term = t.term) AS videos
           FROM terms t ORDER BY t.active DESC, t.term"""
    ).fetchall()
    if not rows:
        print("no terms yet: track.py add \"term\"")
    for r in rows:
        state = "active" if r["active"] else "paused"
        print(f"{r['term']:30s} {state:6s} videos={r['videos']:<5d} last_ok={r['last_ok'] or '-'}")
    return 0


def device_ready(serial: str) -> bool:
    out = subprocess.run([sg.ADB, "devices"], capture_output=True, text=True).stdout
    return any(line.split("\t") == [serial, "device"] for line in out.splitlines())


def cmd_run(con, args) -> int:
    DATA.mkdir(exist_ok=True)
    lock = open(DATA / "track.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another track.py run is in progress", file=sys.stderr)
        return 1
    if not device_ready(args.serial):
        print(f"device {args.serial} not connected (start the Genymotion emulator)", file=sys.stderr)
        return 2

    terms = args.terms or [r["term"] for r in con.execute("SELECT term FROM terms WHERE active = 1 ORDER BY term")]
    if not terms:
        print("no active terms: track.py add \"term\"", file=sys.stderr)
        return 1
    tabs = [t.strip() for t in args.tabs.split(",") if t.strip()]
    regions = [r.strip() for r in args.regions.split(",") if r.strip()] or [""]

    dev = sg.Device(args.serial, None, use_nidump=not args.stock_dump)
    sg.ensure_app(dev)
    batch = datetime.now().strftime("%Y%m%d_%H%M%S")
    failures = 0
    for term in terms:
        fresh = con.execute(
            "SELECT 1 FROM runs WHERE term = ? AND status = 'ok' AND tab IN ('videos', 'top') LIMIT 1", (term,)
        ).fetchone() is None
        date = args.backfill if fresh and args.backfill else args.date
        if not args.no_extras:
            failures += not run_extras(con, dev, batch, term)
        if args.details > 0:
            failures += not run_details(con, dev, batch, term, date, args.details)
        for region in regions:
            for tab in tabs:
                failures += not run_slice(con, dev, batch, term, tab, date, region, args)
    if not args.no_links:
        # Creators of videos seen in this batch: ids/URLs + views/shares via yt-dlp.
        started = con.execute("SELECT MIN(started_at) FROM runs WHERE batch = ?", (batch,)).fetchone()[0]
        handles = [r[0] for r in con.execute(
            "SELECT DISTINCT handle FROM videos WHERE last_seen >= ? ORDER BY last_seen DESC", (started,))]
        print(f"links: {len(handles)} creators", file=sys.stderr, flush=True)
        st = links.link(con, handles, log=lambda m: print(m, file=sys.stderr, flush=True))
        print(f"links: {st}", file=sys.stderr)
    if not args.no_web:
        failures += run_web(con, batch, terms, load_sources(args.sources))
    print(f"batch {batch} done, {failures} failed slice(s)", file=sys.stderr)
    return 1 if failures else 0


# ---------------------------------------------------------------- other platforms
# Modules in ../sources/ (YouTube Shorts, Google Trends, TikTok Creative Center,
# Pinterest, Reddit). Contract: SCHEMA, collect(con, term, run_id, seen_at) -> dict,
# report(con, term) -> list[str]; optional collect_global / report_global.
SOURCES_DIR = HERE.parent / "sources"
WEB_SOURCES = ["gtrends", "youtube", "creative_center", "pinterest", "reddit"]


def load_sources(names: str | None = None) -> dict:
    wanted = [n.strip() for n in names.split(",") if n.strip()] if names else WEB_SOURCES
    if str(HERE.parent) not in sys.path:
        sys.path.insert(0, str(HERE.parent))
    mods = {}
    for name in wanted:
        if not (SOURCES_DIR / f"{name}.py").exists():
            continue
        try:
            mods[name] = importlib.import_module(f"sources.{name}")
        except Exception as exc:  # noqa: BLE001 - one broken source must not stop the rest
            print(f"source {name}: import failed: {exc}", file=sys.stderr)
    return mods


def ensure_source_schema(con, mods: dict) -> None:
    for mod in mods.values():
        if getattr(mod, "SCHEMA", ""):
            con.executescript(mod.SCHEMA)
    con.commit()


def run_web(con, batch: str, terms: list[str], mods: dict) -> int:
    """Run every loaded source for every term (+ global feeds once). Returns failures."""
    ensure_source_schema(con, mods)
    failures = 0
    blocked: set[str] = set()  # sources that raised a *Blocked error (e.g. Google 429s)

    def one(name: str, term: str, fn) -> None:
        nonlocal failures
        if name in blocked:
            print(f"  [{term}] {name}: skipped (blocked earlier in this batch)", file=sys.stderr, flush=True)
            return
        run_id = con.execute(
            "INSERT INTO runs (batch, term, tab, date_filter, region, started_at, status)"
            " VALUES (?, ?, ?, '', '', ?, 'running')",
            (batch, term, name, now_iso()),
        ).lastrowid
        con.commit()
        try:
            summary = fn(con, run_id, now_iso()) or {}
            status = summary.get("status", "ok")
            con.execute(
                "UPDATE runs SET status = ?, finished_at = ?, error = ?, related = ? WHERE id = ?",
                ("ok" if status == "ok" else status, now_iso(), summary.get("reason"),
                 json.dumps(summary, ensure_ascii=False, default=str), run_id),
            )
            print(f"  [{term}] {name}: {summary}", file=sys.stderr, flush=True)
        except Exception as exc:  # noqa: BLE001
            con.rollback()
            con.execute(
                "UPDATE runs SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
                (str(exc)[:500], now_iso(), run_id),
            )
            failures += 1
            if "Blocked" in type(exc).__name__:
                blocked.add(name)  # don't spend minutes of backoff on every remaining term
            print(f"  [{term}] {name} error: {exc}", file=sys.stderr, flush=True)
        con.commit()

    for name, mod in mods.items():
        if hasattr(mod, "collect_global"):
            one(name + "_global", "*", lambda c, rid, ts, m=mod: m.collect_global(c, rid, ts))
        for term in terms:
            one(name, term, lambda c, rid, ts, m=mod, t=term: m.collect(c, t, rid, ts))
    return failures


def cmd_web(con, args) -> int:
    """Other platforms only (no emulator needed)."""
    terms = args.terms or [r["term"] for r in con.execute("SELECT term FROM terms WHERE active = 1 ORDER BY term")]
    mods = load_sources(args.sources)
    if not mods:
        print(f"no source modules found in {SOURCES_DIR}", file=sys.stderr)
        return 1
    batch = datetime.now().strftime("%Y%m%d_%H%M%S")
    print(f"web batch {batch}: {', '.join(mods)} × {len(terms)} terms", file=sys.stderr)
    failures = run_web(con, batch, terms, mods)
    print(f"web batch {batch} done, {failures} failure(s)", file=sys.stderr)
    return 1 if failures else 0


def cmd_links(con, args) -> int:
    handles = [h.lstrip("@").lower() for h in args.handles] or None
    st = links.link(con, handles, playlist_end=args.playlist_end, refresh_hours=args.refresh_hours,
                    log=lambda m: print(m, file=sys.stderr, flush=True))
    total = con.execute("SELECT COUNT(*), COUNT(tiktok_id) FROM videos").fetchone()
    print(f"{st}\nvideos linked: {total[1]}/{total[0]}")
    return 0


def run_extras(con, dev, batch, term) -> bool:
    """Insights panel + related searches + Hashtags tab, from an unfiltered search."""
    started = now_iso()
    run_id = con.execute(
        "INSERT INTO runs (batch, term, tab, date_filter, region, started_at, status)"
        " VALUES (?, ?, 'extras', 'all', 'All regions', ?, 'running')",
        (batch, term, started),
    ).lastrowid
    con.commit()
    shots = DATA / "insights"
    shots.mkdir(exist_ok=True)
    png = shots / f"{batch}_{sg.slug(term)}.png"
    print(f"[{term}] extras", file=sys.stderr, flush=True)
    try:
        out = extras.collect_extras(dev, term, png)
    except Exception as exc:  # noqa: BLE001
        con.execute(
            "UPDATE runs SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            (str(exc)[:500], now_iso(), run_id),
        )
        con.commit()
        print(f"  extras error: {exc}", file=sys.stderr)
        return False
    seen = now_iso()
    ins = out["insights"]
    if ins:
        con.execute(
            "INSERT OR REPLACE INTO insights (run_id, term, seen_at, popularity, saturation, badge, subtopics, screenshot)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, term, seen, ins.get("popularity"), ins.get("saturation"), ins.get("badge") or None,
             json.dumps(ins.get("subtopics") or [], ensure_ascii=False), str(png.relative_to(HERE))),
        )
    for h in out["hashtags"]:
        con.execute(
            "INSERT OR REPLACE INTO hashtag_stats (run_id, term, hashtag, posts, posts_text, position, seen_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, term, h["hashtag"], h["posts"], h["posts_text"], h["position"], seen),
        )
    for i, q in enumerate(out["related"]):
        con.execute(
            "INSERT OR REPLACE INTO related_searches (run_id, term, query, position, seen_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, term, q, i, seen),
        )
    con.execute(
        "UPDATE runs SET status = 'ok', finished_at = ?, n_cards = ?, related = ? WHERE id = ?",
        (now_iso(), len(out["hashtags"]), json.dumps(out["related"], ensure_ascii=False), run_id),
    )
    con.commit()
    pop = f"popularity={ins.get('popularity')} saturation={ins.get('saturation')}" if ins else "no insights panel"
    print(f"  {pop}, {len(out['hashtags'])} hashtags, {len(out['related'])} related", file=sys.stderr)
    return True


def run_details(con, dev, batch, term, date, limit) -> bool:
    """Open up to `limit` Videos-tab results: views, comments, saves, comment words, creator."""
    run_id = con.execute(
        "INSERT INTO runs (batch, term, tab, date_filter, region, started_at, status)"
        " VALUES (?, ?, 'details', ?, 'All regions', ?, 'running')",
        (batch, term, date, now_iso()),
    ).lastrowid
    con.commit()
    recent = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat(timespec="seconds")
    skip = {
        (r["handle"], r["caption"])
        for r in con.execute(
            "SELECT v.handle, v.caption FROM video_details d JOIN videos v ON v.id = d.video_id"
            " WHERE d.term = ? AND d.seen_at >= ?",
            (term, recent),
        )
    }
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")

    def creator_cached(handle: str) -> bool:
        return con.execute(
            "SELECT 1 FROM creators WHERE handle = ? AND seen_at >= ? AND followers IS NOT NULL", (handle, week_ago)
        ).fetchone() is not None

    print(f"[{term}] details (up to {limit}, {date})", file=sys.stderr, flush=True)
    try:
        rows = details.collect_details(
            dev, term, "videos", date, limit, DATA / "details" / batch, skip, creator_cached
        )
    except Exception as exc:  # noqa: BLE001
        con.execute(
            "UPDATE runs SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            (str(exc)[:500], now_iso(), run_id),
        )
        con.commit()
        print(f"  details error: {exc}", file=sys.stderr)
        return False
    n_new = 0
    for row in rows:
        seen = now_iso()
        label = row.get("grid_date", "")
        card = sg.Card(
            handle=row["handle"], caption=row["caption"], date_label=label,
            posted_at_approx=sg.approx_posted(label, datetime.now(timezone.utc)),
            likes_text=row.get("grid_likes", ""), likes=row.get("likes"),
            hashtags=sorted({t.lower() for t in sg.HASHTAG_RE.findall(row["caption"])}),
            term=term, tab="videos", seen_at=seen,
        )
        video_id, is_new = upsert_video(con, card)
        n_new += is_new
        con.execute(
            "INSERT OR REPLACE INTO video_details (run_id, video_id, term, seen_at, views, likes, comments, saves,"
            " shares, sound, creator_name, posted_date, note, comment_words) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, video_id, term, seen, row.get("views"), row.get("likes"), row.get("comments"), row.get("saves"),
             row.get("shares"), row.get("sound"), row.get("creator_name"), row.get("posted_date"), row.get("note"),
             json.dumps(row.get("comment_words") or [], ensure_ascii=False)),
        )
        if row.get("followers") is not None:
            con.execute(
                "INSERT INTO creators (handle, name, followers, creator_likes, seen_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(handle) DO UPDATE SET name = excluded.name, followers = excluded.followers,"
                " creator_likes = excluded.creator_likes, seen_at = excluded.seen_at",
                (row["handle"].lower(), row.get("creator_name"), row["followers"], row.get("creator_likes"), seen),
            )
    con.execute(
        "UPDATE runs SET status = 'ok', finished_at = ?, n_cards = ?, n_new = ? WHERE id = ?",
        (now_iso(), len(rows), n_new, run_id),
    )
    con.commit()
    print(f"  {len(rows)} videos opened", file=sys.stderr)
    return True


def run_slice(con, dev, batch, term, tab, date, region, args) -> bool:
    slice_args = argparse.Namespace(
        tab=tab, sort="relevance", date=date, region=region,
        max_scrolls=args.max_scrolls, stall_limit=4, scroll_wait=1.8, keep_dumps=False,
    )
    started = now_iso()
    cur = con.execute(
        "INSERT INTO runs (batch, term, tab, date_filter, region, started_at, status) VALUES (?, ?, ?, ?, ?, ?, 'running')",
        (batch, term, tab, date, region or "All regions", started),
    )
    run_id = cur.lastrowid
    con.commit()
    cards: list[sg.Card] = []
    related: set[str] = set()
    print(f"[{term}] {tab} / {date} / {region or 'all regions'}", file=sys.stderr, flush=True)
    try:
        sg.collect(dev, term, slice_args, cards, related)
    except Exception as exc:  # noqa: BLE001 - record and continue with the next slice
        con.execute(
            "UPDATE runs SET status = 'error', error = ?, finished_at = ?, n_cards = ? WHERE id = ?",
            (str(exc)[:500], now_iso(), len(cards), run_id),
        )
        con.commit()
        print(f"  error: {exc}", file=sys.stderr)
        shot = DATA / "errors"
        shot.mkdir(exist_ok=True)
        dev.screenshot(shot / f"{batch}_{sg.slug(term)}_{tab}.png")
        return False
    n_new = 0
    for pos, card in enumerate(cards):
        video_id, is_new = upsert_video(con, card)
        n_new += is_new
        con.execute(
            "INSERT OR REPLACE INTO sightings (run_id, video_id, term, tab, position, date_label, likes, seen_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, video_id, term, tab, pos, card.date_label, card.likes, card.seen_at),
        )
    con.execute(
        "UPDATE runs SET status = 'ok', finished_at = ?, n_cards = ?, n_new = ?, related = ? WHERE id = ?",
        (now_iso(), len(cards), n_new, json.dumps(sorted(related), ensure_ascii=False), run_id),
    )
    con.commit()
    print(f"  {len(cards)} videos, {n_new} new", file=sys.stderr)
    return True


def cmd_report(con, args) -> int:
    """Per term and posting day: videos, likes; plus a 24h-vs-previous-days momentum line."""
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).date().isoformat()
    terms = args.terms or [r["term"] for r in con.execute("SELECT term FROM terms ORDER BY active DESC, term")]
    rows_out = []
    for term in terms:
        vids = con.execute(
            """SELECT v.id, v.posted_at_approx, v.hashtags, MAX(s.likes) AS likes,
                      GROUP_CONCAT(DISTINCT s.tab) AS tabs
               FROM sightings s JOIN videos v ON v.id = s.video_id
               WHERE s.term = ? GROUP BY v.id""",
            (term,),
        ).fetchall()
        by_day: dict[str, list] = defaultdict(list)
        undated = 0
        for v in vids:
            day = (v["posted_at_approx"] or "")[:10]
            if not day:
                undated += 1
                continue
            if day >= since:
                by_day[day].append(v)
        days = sorted(by_day)
        print(f"\n== {term}  ({len(vids)} videos tracked, {undated} undated)")
        if not days:
            print("   no dated videos in range")
            print_extras(con, term)
            continue
        for day in days:
            vs = by_day[day]
            likes = sum(v["likes"] or 0 for v in vs)
            tags = Counter(t for v in vs for t in v["hashtags"].split()).most_common(4)
            print(f"   {day}  videos={len(vs):4d}  likes={likes:>10,d}  {' '.join('#' + t for t, _ in tags)}")
            rows_out.append({"term": term, "day": day, "videos": len(vs), "likes": likes,
                             "top_hashtags": " ".join(t for t, _ in tags)})
        growth = like_growth(con, term)
        if growth:
            print(f"   like growth between sightings: {growth}")
        print_extras(con, term)
    if any(hasattr(m, "report_global") for m in report_sources(con).values()):
        print("\n== global feeds")
        print_sources(con, None)
    if args.csv:
        out = Path(args.csv)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["term", "day", "videos", "likes", "top_hashtags"])
            w.writeheader()
            w.writerows(rows_out)
        print(f"\nwrote {out}")
    return 0


_REPORT_SOURCES: dict | None = None


def report_sources(con) -> dict:
    global _REPORT_SOURCES
    if _REPORT_SOURCES is None:
        _REPORT_SOURCES = load_sources()
        ensure_source_schema(con, _REPORT_SOURCES)
    return _REPORT_SOURCES


def print_sources(con, term: str | None) -> None:
    """Other-platform lines for a term, or the global feeds when term is None."""
    for name, mod in report_sources(con).items():
        fn = getattr(mod, "report" if term else "report_global", None)
        if fn is None:
            continue
        try:
            lines = fn(con, term) if term else fn(con)
        except Exception as exc:  # noqa: BLE001
            lines = [f"(report failed: {exc})"]
        if lines:
            print(f"   [{name}]")
            for line in lines:
                print(f"     {line.removeprefix('   ')}")  # some modules pre-indent by 3


def print_extras(con, term: str) -> None:
    ins = con.execute(
        "SELECT seen_at, popularity, saturation, badge, subtopics FROM insights WHERE term = ? ORDER BY seen_at",
        (term,),
    ).fetchall()
    if ins:
        last = ins[-1]
        hist = " → ".join(f"{r['popularity']}/{r['saturation']}" for r in ins[-6:])
        subs = ", ".join(f"{s['label']} {s['pct']}%" for s in json.loads(last["subtopics"] or "[]"))
        badge = f" [{last['badge']}]" if last["badge"] else ""
        print(f"   insights popularity/saturation: {hist}{badge}")
        if subs:
            print(f"   creators posting about: {subs}")
    tags = con.execute(
        """SELECT hashtag, MIN(seen_at) AS t0, MAX(seen_at) AS t1,
                  (SELECT posts FROM hashtag_stats h2 WHERE h2.term = h.term AND h2.hashtag = h.hashtag
                   ORDER BY seen_at LIMIT 1) AS p0,
                  (SELECT posts FROM hashtag_stats h2 WHERE h2.term = h.term AND h2.hashtag = h.hashtag
                   ORDER BY seen_at DESC LIMIT 1) AS p1
           FROM hashtag_stats h WHERE term = ? GROUP BY hashtag""",
        (term,),
    ).fetchall()
    if tags:
        moving = []
        for t in tags:
            hours = (datetime.fromisoformat(t["t1"]) - datetime.fromisoformat(t["t0"])).total_seconds() / 3600
            if hours >= 12 and t["p0"] is not None and t["p1"] is not None:
                moving.append(((t["p1"] - t["p0"]) / hours * 24, t["hashtag"], t["p1"]))
        biggest = sorted(tags, key=lambda t: t["p1"] or 0, reverse=True)[:5]
        print("   hashtags (posts): " + ", ".join(f"#{t['hashtag']} {t['p1']:,}" for t in biggest if t["p1"] is not None))
        if moving:
            moving.sort(reverse=True)
            print("   fastest hashtags (posts/day): " + ", ".join(f"#{h} +{v:,.0f}" for v, h, _ in moving[:5]))
    det = con.execute(
        """SELECT v.handle, d.views, d.likes, d.comments, d.saves, d.comment_words, c.followers
           FROM video_details d JOIN videos v ON v.id = d.video_id
           LEFT JOIN creators c ON c.handle = v.handle
           WHERE d.term = ? AND d.run_id IN (SELECT MAX(run_id) FROM video_details WHERE term = ? GROUP BY video_id)""",
        (term, term),
    ).fetchall()
    if det:
        views = sorted(r["views"] for r in det if r["views"])
        eng = sorted(
            ((r["likes"] or 0) + (r["comments"] or 0) + (r["saves"] or 0)) / r["views"] for r in det if r["views"]
        )
        top = max(det, key=lambda r: r["views"] or 0)
        line = f"   opened videos: {len(det)}"
        if views:
            line += (f", median views {views[len(views) // 2]:,}, median engagement {eng[len(eng) // 2]:.1%},"
                     f" top @{top['handle']} {top['views']:,} views")
        print(line)
        words = Counter()
        for r in det:
            for w in json.loads(r["comment_words"] or "[]"):
                words[w["word"]] += w["count"]
        if words:
            print("   comment words: " + ", ".join(f"{w} ({n})" for w, n in words.most_common(10)))
    linked = con.execute(
        """SELECT v.handle, v.url, s.views, s.likes, s.comments, s.shares, s.saves,
                  (SELECT views FROM video_stats s0 WHERE s0.video_id = v.id ORDER BY seen_at LIMIT 1) AS views0,
                  (SELECT seen_at FROM video_stats s0 WHERE s0.video_id = v.id ORDER BY seen_at LIMIT 1) AS t0,
                  s.seen_at AS t1
           FROM videos v JOIN video_stats s ON s.video_id = v.id
           WHERE v.id IN (SELECT DISTINCT video_id FROM sightings WHERE term = ?)
             AND s.seen_at = (SELECT MAX(seen_at) FROM video_stats s2 WHERE s2.video_id = v.id)""",
        (term,),
    ).fetchall()
    n_total = con.execute("SELECT COUNT(DISTINCT video_id) FROM sightings WHERE term = ?", (term,)).fetchone()[0]
    if linked:
        views = sorted(r["views"] or 0 for r in linked)
        shares = sum(r["shares"] or 0 for r in linked)
        print(f"   linked (yt-dlp): {len(linked)}/{n_total} videos, median views {views[len(views) // 2]:,},"
              f" total views {sum(views):,}, total shares {shares:,}")
        growth = []
        for r in linked:
            hours = (datetime.fromisoformat(r["t1"]) - datetime.fromisoformat(r["t0"])).total_seconds() / 3600
            if hours >= 6 and r["views0"] is not None and r["views"] is not None:
                growth.append((r["views"] - r["views0"]) / hours * 24)
        if growth:
            growth.sort()
            print(f"   view growth: median {growth[len(growth) // 2]:,.0f} views/day over {len(growth)} videos")
        for r in sorted(linked, key=lambda r: r["views"] or 0, reverse=True)[:3]:
            print(f"     {r['views'] or 0:>10,} views  {r['shares'] or 0:>6,} shares  {r['url']}")
    rel = con.execute(
        "SELECT query FROM related_searches WHERE term = ? AND run_id = (SELECT MAX(run_id) FROM related_searches WHERE term = ?)"
        " ORDER BY position",
        (term, term),
    ).fetchall()
    if rel:
        print("   people also search for: " + "; ".join(r["query"] for r in rel))
    print_sources(con, term)


def like_growth(con, term: str) -> str:
    """Median likes/hour for videos of this term seen in at least two runs."""
    rows = con.execute(
        """SELECT s.video_id, s.seen_at, s.likes FROM sightings s
           WHERE s.term = ? AND s.likes IS NOT NULL ORDER BY s.video_id, s.seen_at""",
        (term,),
    ).fetchall()
    per_video: dict[int, list] = defaultdict(list)
    for r in rows:
        per_video[r["video_id"]].append(r)
    rates = []
    for obs in per_video.values():
        first, last = obs[0], obs[-1]
        hours = (datetime.fromisoformat(last["seen_at"]) - datetime.fromisoformat(first["seen_at"])).total_seconds() / 3600
        if hours >= 1:
            rates.append((last["likes"] - first["likes"]) / hours)
    if not rates:
        return ""
    rates.sort()
    return f"median {rates[len(rates) // 2]:.1f} likes/h over {len(rates)} re-seen videos"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="start tracking terms")
    a.add_argument("terms", nargs="+")
    r = sub.add_parser("remove", help="pause terms (keeps history)")
    r.add_argument("terms", nargs="+")
    sub.add_parser("list", help="show tracked terms")
    run = sub.add_parser("run", help="collect all active terms once")
    run.add_argument("terms", nargs="*", help="only these terms (default: all active)")
    run.add_argument("--tabs", default="videos,top")
    run.add_argument("--date", choices=sg.DATE_OPTIONS, default="24h")
    run.add_argument("--backfill", choices=[*sg.DATE_OPTIONS, ""], default="week",
                     help="window for a term's first run ('' to disable)")
    run.add_argument("--regions", default="", help='comma list of Regions labels, e.g. "France,Germany"')
    run.add_argument("--max-scrolls", type=int, default=120)
    run.add_argument("--serial", default="127.0.0.1:6555")
    run.add_argument("--stock-dump", action="store_true")
    run.add_argument("--no-extras", action="store_true", help="skip Insights OCR / hashtags / related")
    run.add_argument("--details", type=int, default=5,
                     help="open up to N Videos-tab results per term for views/comments/saves (~15 s each, 0 = off)")
    run.add_argument("--no-links", action="store_true", help="skip yt-dlp id/URL + views/shares lookup")
    run.add_argument("--no-web", action="store_true", help="skip other platforms (Trends, YouTube, Reddit, ...)")
    run.add_argument("--sources", default="", help=f"comma list from {','.join(WEB_SOURCES)} (default: all)")
    web = sub.add_parser("web", help="collect other platforms only (no emulator)")
    web.add_argument("terms", nargs="*", help="default: all active terms")
    web.add_argument("--sources", default="", help=f"comma list from {','.join(WEB_SOURCES)} (default: all)")
    lk = sub.add_parser("links", help="match videos to TikTok ids/URLs and fetch views/shares via yt-dlp")
    lk.add_argument("handles", nargs="*", help="only these creators (default: all not fetched recently)")
    lk.add_argument("--playlist-end", type=int, default=60, help="recent posts to list per creator")
    lk.add_argument("--refresh-hours", type=float, default=20)
    rep = sub.add_parser("report", help="per-term daily series")
    rep.add_argument("terms", nargs="*")
    rep.add_argument("--days", type=int, default=14)
    rep.add_argument("--csv", default="", help="also write the series to this CSV")
    args = p.parse_args()

    con = connect()
    try:
        return {"add": cmd_add, "remove": cmd_remove, "list": cmd_list, "run": cmd_run, "report": cmd_report,
                "links": cmd_links, "web": cmd_web}[
            args.cmd
        ](con, args)
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
