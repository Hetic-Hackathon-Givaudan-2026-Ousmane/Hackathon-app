#!/usr/bin/env python3
"""Google Trends source for the trend tracker (stdlib only, no pytrends).

Talks to the same web endpoints the trends.google.com explore page uses:

    GET /trends/explore                          -> anonymous NID cookie (often answers 429, cookie still set)
    GET /trends/api/explore?req=...              -> widget list, each with a request + short-lived token
    GET /trends/api/widgetdata/multiline         -> interest over time (TIMESERIES widget)
    GET /trends/api/widgetdata/comparedgeo       -> interest by country (GEO_MAP widget)
    GET /trends/api/widgetdata/relatedsearches   -> related queries, top + rising (RELATED_QUERIES widget)

Every JSON body starts with a ")]}'" guard that is stripped before parsing.

Per term, `collect` stores (worldwide, web search unless noted):
    7d   hourly interest      ("now 7-d")
    90d  daily interest       ("today 3-m")
    30d  daily interest, interest by country, related queries top/rising ("today 1-m")
    30d  daily YouTube-search interest (property=youtube), best effort

Trends values are RELATIVE: 0-100 within one request window (100 = the peak of that
window). Every row keeps its window + run, and `gt_requests` keeps the exact time range
and request time; never compare values across different requests as if absolute.

Standalone smoke test against a scratch DB:

    uv run --python 3.12 --no-project python gtrends.py --db /private/tmp/gt_test.db "dubai chocolate" pistachio
"""

from __future__ import annotations

import http.cookiejar
import json
import random
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SCHEMA = """
-- gtrends.py: Google Trends (runs.tab = 'gtrends'). Values are 0-100 relative to the
-- peak of their own request window; compare shapes within a request, not across runs.
CREATE TABLE IF NOT EXISTS gt_requests (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    widget      TEXT NOT NULL,              -- TIMESERIES | GEO_MAP | RELATED_QUERIES
    win         TEXT NOT NULL,              -- 7d | 30d | 90d
    property    TEXT NOT NULL,              -- '' = web search, 'youtube'
    time_range  TEXT,                       -- as resolved by Google, e.g. "2026-11-01 2026-12-01"
    resolution  TEXT,                       -- HOUR | DAY | COUNTRY
    seen_at     TEXT NOT NULL,              -- when this request was made (UTC)
    n_rows      INTEGER,
    PRIMARY KEY (run_id, term, widget, win, property)
);
CREATE TABLE IF NOT EXISTS gt_series (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    win         TEXT NOT NULL,              -- 7d (hourly) | 30d | 90d (daily)
    property    TEXT NOT NULL,              -- '' = web search, 'youtube'
    ts          TEXT NOT NULL,              -- bucket start, ISO UTC
    value       INTEGER NOT NULL,           -- 0-100 within this request
    is_partial  INTEGER NOT NULL DEFAULT 0, -- last bucket still filling
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, term, win, property, ts)
);
CREATE INDEX IF NOT EXISTS gt_series_term ON gt_series(term, win, property, run_id);
CREATE TABLE IF NOT EXISTS gt_regions (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    win         TEXT NOT NULL,              -- 30d
    geo_code    TEXT NOT NULL,              -- ISO country code
    geo_name    TEXT NOT NULL,
    value       INTEGER NOT NULL,           -- 0-100, share of searches relative to top country
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, term, win, geo_code)
);
CREATE TABLE IF NOT EXISTS gt_related (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    win         TEXT NOT NULL,              -- 30d
    kind        TEXT NOT NULL,              -- top | rising
    position    INTEGER NOT NULL,
    query       TEXT NOT NULL,
    value       INTEGER,                    -- top: 0-100; rising: % growth (Breakout ~ >5000)
    formatted   TEXT,                       -- "100", "+250%", "Breakout"
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, term, win, kind, query)
);
"""

BASE = "https://trends.google.com"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HL = "en-US"
TZ = "0"                       # minutes offset; 0 => timestamps in UTC
GEO = ""                       # worldwide
MIN_INTERVAL = 2.0             # polite gap between any two requests (seconds, + jitter)
BACKOFF = [15, 45, 90]         # waits after successive 429s before giving up (seconds, + jitter)
TIMEOUT = 25
INCLUDE_YOUTUBE = True

WINDOWS = {"7d": "now 7-d", "30d": "today 1-m", "90d": "today 3-m"}
WIDGET_PATH = {
    "TIMESERIES": "widgetdata/multiline",
    "GEO_MAP": "widgetdata/comparedgeo",
    "RELATED_QUERIES": "widgetdata/relatedsearches",
}


class GTrendsError(RuntimeError):
    pass


class GTrendsBlocked(GTrendsError):
    """Google kept answering 429 after all retries."""


# ---------------------------------------------------------------- http
class _Session:
    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.opener.addheaders = [
            ("User-Agent", UA),
            ("Accept-Language", "en-US,en;q=0.9"),
            ("Accept", "application/json, text/plain, */*"),
            ("Referer", f"{BASE}/trends/explore"),
        ]
        self.last = 0.0
        self.has_cookie = False
        self.stats = {"requests": 0, "http_429": 0, "slept_429": 0.0}

    def _pace(self) -> None:
        wait = self.last + MIN_INTERVAL + random.uniform(0, 1.0) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()

    def _cookie(self) -> None:
        """trends.google.com sets an anonymous NID cookie even when it answers 429."""
        self._pace()
        try:
            self.opener.open(f"{BASE}/trends/explore?geo=US&hl={HL}", timeout=TIMEOUT).read()
        except urllib.error.HTTPError:
            pass
        except urllib.error.URLError as e:
            raise GTrendsError(f"cannot reach {BASE}: {e.reason}") from e
        self.has_cookie = any(c.name == "NID" for c in self.jar)

    def api(self, path: str, params: dict) -> dict:
        if not self.has_cookie:
            self._cookie()
        url = f"{BASE}/trends/api/{path}?" + urllib.parse.urlencode({"hl": HL, "tz": TZ, **params})
        attempt = 0
        while True:
            self._pace()
            self.stats["requests"] += 1
            try:
                with self.opener.open(url, timeout=TIMEOUT) as r:
                    body = r.read().decode("utf-8")
                break
            except urllib.error.HTTPError as e:
                transient = e.code == 429 or e.code >= 500
                if e.code == 429:
                    self.stats["http_429"] += 1
                if not transient:
                    raise GTrendsError(f"{path}: HTTP {e.code}") from e
                if attempt >= len(BACKOFF):
                    if e.code == 429:
                        raise GTrendsBlocked(
                            f"Google Trends rate limit (HTTP 429) on {path} after {attempt + 1} tries "
                            f"and {sum(BACKOFF):.0f}s of backoff; try again later or from another network"
                        ) from e
                    raise GTrendsError(f"{path}: HTTP {e.code} after {attempt + 1} tries") from e
                wait = BACKOFF[attempt] + random.uniform(0, 5)
                if e.code == 429:
                    self.stats["slept_429"] += wait
                    print(f"   gtrends: 429 on {path}, sleeping {wait:.0f}s", file=sys.stderr)
                    self.jar.clear()  # a fresh cookie sometimes clears the block
                    self.has_cookie = False
                time.sleep(wait)
                if not self.has_cookie:
                    self._cookie()
                attempt += 1
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt >= len(BACKOFF):
                    raise GTrendsError(f"{path}: {getattr(e, 'reason', e)}") from e
                time.sleep(5 * (attempt + 1))
                attempt += 1
        start = body.find("{")
        if start < 0:
            raise GTrendsError(f"{path}: unexpected response {body[:80]!r}")
        return json.loads(body[start:])

    def explore(self, term: str, timeframe: str, prop: str = "") -> dict[str, dict]:
        req = {"comparisonItem": [{"keyword": term, "geo": GEO, "time": timeframe}], "category": 0, "property": prop}
        data = self.api("explore", {"req": json.dumps(req)})
        return {w["id"]: w for w in data.get("widgets", []) if w.get("id") in WIDGET_PATH}

    def widget(self, w: dict) -> dict:
        return self.api(WIDGET_PATH[w["id"]], {"req": json.dumps(w["request"]), "token": w["token"]})


_session: _Session | None = None


def _sess() -> _Session:
    global _session
    if _session is None:
        _session = _Session()
    return _session


# ---------------------------------------------------------------- collect
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(epoch: str) -> str:
    return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat(timespec="seconds")


def _time_range(w: dict) -> str | None:
    r = w.get("request", {})
    if "time" in r:
        return r["time"].replace("\\", "")
    items = r.get("comparisonItem") or [{}]
    t = items[0].get("time") or r.get("restriction", {}).get("time")
    return t.replace("\\", "") if t else None


def _log_request(con, run_id, term, w, win, prop, n_rows) -> None:
    con.execute(
        "INSERT OR REPLACE INTO gt_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, term, w["id"], win, prop, _time_range(w), w["request"].get("resolution"), _now(), n_rows),
    )


def _series(con, s, run_id, term, w, win, prop, seen_at) -> int:
    data = s.widget(w)
    rows = []
    for p in data.get("default", {}).get("timelineData", []):
        if not (p.get("hasData") or [False])[0]:
            continue
        rows.append((run_id, term, win, prop, _iso(p["time"]), int(p["value"][0]), int(bool(p.get("isPartial"))), seen_at))
    con.executemany("INSERT OR REPLACE INTO gt_series VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    _log_request(con, run_id, term, w, win, prop, len(rows))
    return len(rows)


def _regions(con, s, run_id, term, w, win, seen_at) -> int:
    data = s.widget(w)
    rows = [
        (run_id, term, win, g["geoCode"], g["geoName"], int(g["value"][0]), seen_at)
        for g in data.get("default", {}).get("geoMapData", [])
        if (g.get("hasData") or [False])[0] and g["value"][0] > 0
    ]
    con.executemany("INSERT OR REPLACE INTO gt_regions VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    _log_request(con, run_id, term, w, win, "", len(rows))
    return len(rows)


def _related(con, s, run_id, term, w, win, seen_at) -> tuple[int, int]:
    data = s.widget(w)
    lists = data.get("default", {}).get("rankedList", [])
    counts = []
    for kind, rl in zip(("top", "rising"), lists + [{}] * (2 - len(lists))):
        kws = rl.get("rankedKeyword", [])
        con.executemany(
            "INSERT OR REPLACE INTO gt_related VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(run_id, term, win, kind, i, k["query"], k.get("value"), k.get("formattedValue"), seen_at)
             for i, k in enumerate(kws, 1)],
        )
        counts.append(len(kws))
    _log_request(con, run_id, term, w, win, "", sum(counts))
    return counts[0], counts[1]


def collect(con: sqlite3.Connection, term: str, run_id: int, seen_at: str) -> dict:
    """Fetch Google Trends for one term and insert gt_* rows. Raises GTrendsBlocked when
    rate-limited past all retries (rows already fetched are committed first), and
    GTrendsError when no core data could be fetched at all."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'gt_series'").fetchone():
        con.executescript(SCHEMA)  # normally applied by the caller's connect()
    s = _sess()
    t0 = time.monotonic()
    before = dict(s.stats)
    out: dict = {"status": "ok"}
    errors: list[str] = []

    def step(name: str, fn, optional: bool = False):
        try:
            return fn()
        except GTrendsBlocked:
            raise
        except Exception as e:  # noqa: BLE001 - one widget failing should not lose the others
            errors.append(f"{name}: {e}")
            if not optional:
                out["status"] = "partial"
            return None

    try:
        w30 = step("explore 30d", lambda: s.explore(term, WINDOWS["30d"])) or {}
        if "GEO_MAP" in w30:
            out["regions"] = step("regions", lambda: _regions(con, s, run_id, term, w30["GEO_MAP"], "30d", seen_at))
        if "RELATED_QUERIES" in w30:
            r = step("related", lambda: _related(con, s, run_id, term, w30["RELATED_QUERIES"], "30d", seen_at))
            if r:
                out["top"], out["rising"] = r
        if "TIMESERIES" in w30:
            out["points_30d"] = step(
                "series 30d", lambda: _series(con, s, run_id, term, w30["TIMESERIES"], "30d", "", seen_at))
        con.commit()

        for win in ("7d", "90d"):
            ws = step(f"explore {win}", lambda: s.explore(term, WINDOWS[win])) or {}
            if "TIMESERIES" in ws:
                out[f"points_{win}"] = step(
                    f"series {win}", lambda: _series(con, s, run_id, term, ws["TIMESERIES"], win, "", seen_at))
            con.commit()

        if INCLUDE_YOUTUBE:
            wy = step("explore yt", lambda: s.explore(term, WINDOWS["30d"], "youtube"), optional=True) or {}
            if "TIMESERIES" in wy:
                out["points_yt_30d"] = step(
                    "series yt", lambda: _series(con, s, run_id, term, wy["TIMESERIES"], "30d", "youtube", seen_at),
                    optional=True)
            con.commit()
    except GTrendsBlocked as e:
        con.commit()
        got = {k: v for k, v in out.items() if k != "status"}
        raise GTrendsBlocked(f"{e} (partial rows kept: {got or 'none'})") from None

    if not any(out.get(k) for k in ("points_7d", "points_90d", "points_30d", "regions", "top")):
        raise GTrendsError("no Google Trends data returned: " + "; ".join(errors or ["empty widgets"]))
    if errors:
        out["errors"] = errors
    out["requests"] = s.stats["requests"] - before["requests"]
    out["http_429"] = s.stats["http_429"] - before["http_429"]
    out["seconds"] = round(time.monotonic() - t0, 1)
    return out


# ---------------------------------------------------------------- report
def _latest_run(con, term: str, table: str, win: str, prop: str | None = None) -> int | None:
    sql = f"SELECT MAX(run_id) FROM {table} WHERE term = ? AND win = ?"
    args: list = [term, win]
    if prop is not None:
        sql += " AND property = ?"
        args.append(prop)
    row = con.execute(sql, args).fetchone()
    return row[0] if row else None


def _points(con, term: str, win: str, prop: str = "") -> list[tuple[str, int, int]]:
    rid = _latest_run(con, term, "gt_series", win, prop)
    if rid is None:
        return []
    return [tuple(r) for r in con.execute(
        "SELECT ts, value, is_partial FROM gt_series WHERE run_id = ? AND term = ? AND win = ? AND property = ? ORDER BY ts",
        (rid, term, win, prop),
    )]


def _avg(xs: list[int]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _direction(recent: float, prev: float) -> str:
    if prev <= 0:
        return "new" if recent > 0 else "flat"
    ch = (recent - prev) / prev
    arrow = "↑" if ch > 0.15 else "↓" if ch < -0.15 else "→"
    return f"{ch:+.0%} {arrow}"


def report(con: sqlite3.Connection, term: str) -> list[str]:
    try:
        con.execute("SELECT 1 FROM gt_series LIMIT 1")
    except sqlite3.OperationalError:
        return []
    lines: list[str] = []

    p7 = [v for _, v, partial in _points(con, term, "7d") if not partial]
    if len(p7) >= 48:
        recent, prev = _avg(p7[-24:]), _avg(p7[:-24])
        lines.append(f"   google 7d (hourly, worldwide): last 24h avg {recent:.0f} vs previous {len(p7) - 24}h"
                     f" avg {prev:.0f} ({_direction(recent, prev)})")

    p90 = [(ts, v) for ts, v, partial in _points(con, term, "90d") if not partial]
    if p90:
        peak_ts, peak = max(p90, key=lambda x: (x[1], x[0]))
        last7, prev7 = _avg([v for _, v in p90[-7:]]), _avg([v for _, v in p90[-14:-7]])
        lines.append(f"   google 90d: peak {peak} on {peak_ts[:10]}, last 7d avg {last7:.0f}"
                     f" vs prior 7d {prev7:.0f} ({_direction(last7, prev7)})")

    py = [v for _, v, partial in _points(con, term, "30d", "youtube") if not partial]
    if len(py) >= 14:
        lines.append(f"   youtube search 30d: last 7d avg {_avg(py[-7:]):.0f} vs prior 7d {_avg(py[-14:-7]):.0f}"
                     f" ({_direction(_avg(py[-7:]), _avg(py[-14:-7]))})")

    rid = _latest_run(con, term, "gt_regions", "30d")
    if rid is not None:
        geo = con.execute(
            "SELECT geo_name, value FROM gt_regions WHERE run_id = ? AND term = ? AND win = '30d'"
            " ORDER BY value DESC, geo_name LIMIT 5", (rid, term)).fetchall()
        if geo:
            lines.append("   google top countries (30d): " + ", ".join(f"{g[0]} {g[1]}" for g in geo))

    rid = _latest_run(con, term, "gt_related", "30d")
    if rid is not None:
        for kind, label in (("rising", "rising"), ("top", "top")):
            rel = con.execute(
                "SELECT query, formatted FROM gt_related WHERE run_id = ? AND term = ? AND win = '30d' AND kind = ?"
                " ORDER BY position LIMIT 5", (rid, term, kind)).fetchall()
            if rel:
                lines.append(f"   google {label} queries (30d): " + ", ".join(f"{q} ({f})" for q, f in rel))
    return lines


# ---------------------------------------------------------------- cli (smoke test)
def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Collect Google Trends for terms into a scratch SQLite DB.")
    ap.add_argument("--db", required=True)
    ap.add_argument("--run-id", type=int, default=1)
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("terms", nargs="+")
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db)
    con.executescript(SCHEMA)
    rc = 0
    for term in a.terms:
        print(f"== {term}")
        if not a.report_only:
            try:
                print("  ", json.dumps(collect(con, term, a.run_id, _now())))
            except GTrendsError as e:
                print(f"   error: {e}")
                rc = 1
        for line in report(con, term):
            print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
