#!/usr/bin/env python3
"""Send a per-term, per-platform summary of the local collection to Passerelle.

Reads the SQLite store written by android/track.py and the sources/ modules
(read-only), builds one "relevé" per (term, platform) with a few headline
indicators, links and related terms, and POSTs them to /api/collecte. Raw rows
(captions, every video, every series point) stay local; only the summary is sent.

    uv run --python 3.12 --no-project python sync.py --dry-run
    COLLECTE_TOKEN=... uv run --python 3.12 --no-project python sync.py --api http://localhost:3000

Term -> Passerelle trend mapping comes from termes.json ({"trend-id": ["term", ...]}).
Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "android" / "data" / "tracker.db"
TERMS_FILE = HERE / "termes.json"
GT_REGIONS_FR = {
    "United States": "États-Unis",
    "United Kingdom": "Royaume-Uni",
    "United Arab Emirates": "Émirats arabes unis",
    "Germany": "Allemagne",
    "France": "France",
    "Singapore": "Singapour",
    "Australia": "Australie",
    "Canada": "Canada",
    "Turkey": "Turquie",
    "Türkiye": "Turquie",
    "Saudi Arabia": "Arabie saoudite",
}


def compact(n: float | int | None) -> str:
    """French compact number: 3 200 000 -> '3,2 M'."""
    if n is None:
        return "?"
    for size, unit in ((1e9, " Md"), (1e6, " M"), (1e3, " k")):
        if abs(n) >= size:
            return f"{n / size:.1f}".rstrip("0").rstrip(".").replace(".", ",") + unit
    return str(int(n))


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value if "T" in value else value + "T12:00:00+00:00")
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def latest(con: sqlite3.Connection, queries: list[tuple[str, tuple]]) -> str | None:
    values = [r[0] for sql, args in queries for r in [con.execute(sql, args).fetchone()] if r and r[0]]
    return max(values) if values else None


def ind(libelle: str, valeur, unite: str | None = None) -> dict | None:
    if valeur is None:
        return None
    out = {"libelle": libelle, "valeur": round(valeur, 1) if isinstance(valeur, float) else valeur}
    if unite:
        out["unite"] = unite
    return out


def releve(term: str, platform: str, collected: str, indicators: list, links=(), related=()) -> dict:
    return {
        "terme": term,
        "plateforme": platform,
        "collecteLe": collected,
        "indicateurs": [i for i in indicators if i][:16],
        "liens": list(links)[:10],
        "associes": [r for r in related if r][:20],
    }


def short(text: str, n: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# --- TikTok (Studio app + yt-dlp links) -------------------------------------------------


def tiktok(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "sightings"):
        return None
    rows = con.execute(
        """SELECT v.id, v.handle, v.caption, v.url, s.views, s.shares
             FROM videos v
             JOIN (SELECT DISTINCT video_id FROM sightings WHERE term = ?) g ON g.video_id = v.id
             LEFT JOIN video_stats s ON s.video_id = v.id
                  AND s.seen_at = (SELECT MAX(seen_at) FROM video_stats WHERE video_id = v.id)""",
        (term,),
    ).fetchall()
    if not rows:
        return None
    collected = latest(con, [
        ("SELECT MAX(seen_at) FROM sightings WHERE term = ?", (term,)),
        ("SELECT MAX(seen_at) FROM insights WHERE term = ?", (term,)),
        ("SELECT MAX(seen_at) FROM hashtag_stats WHERE term = ?", (term,)),
    ])
    # Studio searches are filtered to the past 24 h / week, so every tracked video is recent.
    views = [r[4] for r in rows if r[4] is not None]
    shares = [r[5] for r in rows if r[5] is not None]

    ins = con.execute(
        "SELECT popularity, saturation, badge, subtopics FROM insights WHERE term = ? ORDER BY seen_at DESC LIMIT 1",
        (term,),
    ).fetchone()
    top_sub = None
    if ins and ins[3]:
        subs = json.loads(ins[3])
        if subs:
            top_sub = f"{subs[0]['label']} ({subs[0]['pct']} %)"
    tag = con.execute(
        """SELECT hashtag, posts FROM hashtag_stats WHERE term = ?
             AND run_id = (SELECT MAX(run_id) FROM hashtag_stats WHERE term = ?)
           ORDER BY posts DESC LIMIT 1""",
        (term, term),
    ).fetchone()
    related = [r[0] for r in con.execute(
        """SELECT query FROM related_searches WHERE term = ?
             AND run_id = (SELECT MAX(run_id) FROM related_searches WHERE term = ?) ORDER BY position""",
        (term, term),
    )]
    top = sorted((r for r in rows if r[3] and r[4] is not None), key=lambda r: r[4], reverse=True)[:3]
    links = [{"titre": f"@{r[1]} : {short(r[2])}", "url": r[3], "valeur": f"{compact(r[4])} vues"} for r in top]
    return releve(term, "tiktok", collected, [
        ind("Vidéos récentes suivies", len(rows)),
        ind("Vues cumulées", sum(views) if views else None),
        ind("Vues médianes par vidéo", int(statistics.median(views)) if views else None),
        ind("Partages cumulés", sum(shares) if shares else None),
        ind("Popularité (TikTok)", ins[0] if ins else None, "/100"),
        ind("Saturation (TikTok)", ins[1] if ins else None, "/100"),
        ind("Badge TikTok", ins[2] if ins else None),
        ind("Sous-thème principal", top_sub),
        ind("Hashtag principal", f"#{tag[0]} · {compact(tag[1])} publications" if tag else None),
    ], links, related)


# --- YouTube Shorts ---------------------------------------------------------------------


def youtube(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "yt_sightings"):
        return None
    rows = con.execute(
        """SELECT v.video_id, v.url, v.title, v.channel, v.posted_at, v.posted_precision, s.views
             FROM yt_videos v
             JOIN (SELECT DISTINCT video_id FROM yt_sightings WHERE term = ?) g ON g.video_id = v.video_id
             LEFT JOIN yt_video_stats s ON s.video_id = v.video_id
                  AND s.seen_at = (SELECT MAX(seen_at) FROM yt_video_stats WHERE video_id = v.video_id)""",
        (term,),
    ).fetchall()
    if not rows:
        return None
    collected = latest(con, [("SELECT MAX(seen_at) FROM yt_sightings WHERE term = ?", (term,))])
    now = parse_ts(collected) or datetime.now(timezone.utc)
    recent = sum(
        1 for r in rows
        if r[5] in ("date", "day", "hour") and (p := parse_ts(r[4])) and p >= now - timedelta(days=7)
    )
    views = [r[6] for r in rows if r[6] is not None]
    top = sorted((r for r in rows if r[1] and r[6] is not None), key=lambda r: r[6], reverse=True)[:3]
    links = [{"titre": f"{(r[3] or 'YouTube').strip()} : {short(r[2])}", "url": r[1], "valeur": f"{compact(r[6])} vues"}
             for r in top]
    return releve(term, "youtube", collected, [
        ind("Shorts repérés", len(rows)),
        ind("Publiés sur 7 jours", recent),
        ind("Vues cumulées", sum(views) if views else None),
        ind("Vues médianes par Short", int(statistics.median(views)) if views else None),
    ], links)


# --- Google Trends ----------------------------------------------------------------------


def google_trends(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "gt_series"):
        return None
    run = con.execute(
        "SELECT MAX(run_id), MAX(seen_at) FROM gt_series WHERE term = ? AND win = '90d' AND property = ''", (term,)
    ).fetchone()
    if not run or run[0] is None:
        return None
    series = con.execute(
        "SELECT ts, value FROM gt_series WHERE run_id = ? AND term = ? AND win = '90d' AND property = ''"
        " AND is_partial = 0 ORDER BY ts",
        (run[0], term),
    ).fetchall()
    if not series:
        return None
    values = [v for _, v in series]
    change = None
    if len(values) >= 28:
        recent, before = sum(values[-14:]) / 14, sum(values[-28:-14]) / 14
        change = round((recent / before - 1) * 100) if before else None
    peak_ts, _ = max(series, key=lambda x: x[1])
    regions = [GT_REGIONS_FR.get(r[0], r[0]) for r in con.execute(
        """SELECT geo_name FROM gt_regions WHERE term = ? AND win = '30d'
             AND run_id = (SELECT MAX(run_id) FROM gt_regions WHERE term = ?) ORDER BY value DESC LIMIT 3""",
        (term, term),
    )]
    rising = [f"{q} ({f})" for q, f in con.execute(
        """SELECT query, formatted FROM gt_related WHERE term = ? AND win = '30d' AND kind = 'rising'
             AND run_id = (SELECT MAX(run_id) FROM gt_related WHERE term = ?) ORDER BY position""",
        (term, term),
    )]
    return releve(term, "google_trends", run[1], [
        ind("Intérêt actuel (90 jours)", values[-1], "/100"),
        ind("Évolution sur 2 semaines", change, "%"),
        ind("Pic sur 90 jours", (parse_ts(peak_ts) or datetime.now()).strftime("%d/%m/%Y")),
        ind("Pays en tête", ", ".join(regions) if regions else None),
    ], related=rising)


# --- Pinterest Trends -------------------------------------------------------------------


def pinterest(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "pin_snapshots"):
        return None
    run = con.execute(
        "SELECT MAX(run_id), MAX(seen_at) FROM pin_snapshots WHERE term = ? AND last_value IS NOT NULL", (term,)
    ).fetchone()
    if not run or run[0] is None:
        return None
    snaps = con.execute(
        "SELECT region, mom_change, last_value FROM pin_snapshots WHERE run_id = ? AND term = ?"
        " AND last_value IS NOT NULL ORDER BY region = 'US' DESC, last_value DESC LIMIT 5",
        (run[0], term),
    ).fetchall()
    growing = [f"{k} ({m * 100:+.0f} % sur un mois)" if m is not None else k for k, m in con.execute(
        """SELECT keyword, mom_change FROM pin_keywords WHERE term = ? AND source = 'growing'
             AND run_id = (SELECT MAX(run_id) FROM pin_keywords WHERE term = ?) ORDER BY position LIMIT 8""",
        (term, term),
    )]
    indicators = [ind(f"Intérêt actuel · {snaps[0][0]}", snaps[0][2], "/100")] if snaps else []
    indicators += [
        ind(f"Évolution sur un mois · {region}", round(mom * 100) if mom is not None else None, "%")
        for region, mom, _ in snaps
    ]
    return releve(term, "pinterest", run[1], indicators, related=growing)


# --- Reddit (needs OAuth credentials, see sources/reddit.py) -----------------------------


def reddit(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "rd_term_stats"):
        return None
    row = con.execute(
        "SELECT run_id, seen_at, n_posts, posts_per_day, subreddits, n_comments FROM rd_term_stats"
        " WHERE term = ? ORDER BY seen_at DESC LIMIT 1",
        (term,),
    ).fetchone()
    if not row:
        return None
    top = con.execute(
        """SELECT p.title, p.permalink, p.score, p.subreddit FROM rd_posts p
             JOIN rd_post_terms t ON t.post_id = p.id AND t.term = ? AND t.run_id = ?
           ORDER BY p.score DESC LIMIT 3""",
        (term, row[0]),
    ).fetchall()
    links = [{"titre": f"r/{s} : {short(t)}", "url": f"https://www.reddit.com{p}", "valeur": f"{compact(sc)} votes"}
             for t, p, sc, s in top if p]
    subs = row[4]
    if subs and subs.startswith("["):
        try:
            subs = ", ".join(str(s if isinstance(s, str) else s[0]) for s in json.loads(subs)[:3])
        except (ValueError, TypeError, IndexError):
            pass
    return releve(term, "reddit", row[1], [
        ind("Publications repérées", row[2]),
        ind("Publications par jour", row[3]),
        ind("Commentaires lus", row[5]),
        ind("Subreddits principaux", subs[:120] if isinstance(subs, str) else None),
    ], links)


# --- TikTok Creative Center (blocked on this network so far) -----------------------------


def creative_center(con: sqlite3.Connection, term: str) -> dict | None:
    if not has_table(con, "cc_detail"):
        return None
    row = con.execute(
        "SELECT seen_at, hashtag, country, period, posts, views FROM cc_detail WHERE term = ?"
        " ORDER BY seen_at DESC, views IS NULL, views DESC LIMIT 1",
        (term,),
    ).fetchone()
    if not row:
        return None
    return releve(term, "creative_center", row[0], [
        ind("Hashtag", f"#{row[1]}"),
        ind(f"Publications ({row[3]} j, {row[2]})", row[4]),
        ind(f"Vues ({row[3]} j, {row[2]})", row[5]),
    ])


PLATFORMS = {
    "tiktok": tiktok,
    "youtube": youtube,
    "google_trends": google_trends,
    "pinterest": pinterest,
    "reddit": reddit,
    "creative_center": creative_center,
}


def build(con: sqlite3.Connection, mapping: dict[str, list[str]]) -> dict:
    trend_of = {t.lower(): trend for trend, terms in mapping.items() for t in terms}
    terms = [r[0] for r in con.execute("SELECT term FROM terms WHERE active = 1 ORDER BY term")]
    releves = []
    for term in terms:
        for name, fn in PLATFORMS.items():
            try:
                r = fn(con, term)
            except sqlite3.Error as exc:
                print(f"  {term} / {name}: {exc}", file=sys.stderr)
                continue
            if r and r["collecteLe"] and r["indicateurs"]:
                releves.append(r)
    return {
        "termes": [{"terme": t.lower(), "tendance": trend_of.get(t.lower())} for t in terms],
        "releves": releves,
    }


def send(api: str, token: str, payload: dict) -> dict:
    req = urllib.request.Request(
        api.rstrip("/") + "/api/collecte",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.loads(res.read())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", default=os.environ.get("COLLECTE_DB", str(DEFAULT_DB)))
    p.add_argument("--api", default=os.environ.get("COLLECTE_API_URL", "http://localhost:3000"))
    p.add_argument("--dry-run", action="store_true", help="print the payload instead of sending it")
    args = p.parse_args()

    db = Path(args.db)
    if not db.exists():
        print(f"no store at {db} (run android/track.py first)", file=sys.stderr)
        return 1
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    mapping = json.loads(TERMS_FILE.read_text()) if TERMS_FILE.exists() else {}
    payload = build(con, mapping)
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    token = os.environ.get("COLLECTE_TOKEN", "")
    if not token:
        print("COLLECTE_TOKEN is not set (same value as the API's COLLECTE_TOKEN)", file=sys.stderr)
        return 1
    try:
        result = send(args.api, token, payload)
    except urllib.error.HTTPError as exc:
        print(f"API {exc.code}: {exc.read().decode(errors='replace')[:300]}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"API unreachable at {args.api}: {exc.reason}", file=sys.stderr)
        return 1
    print(f"sent {result['releves']} relevés for {result['termes']} terms to {args.api}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
