#!/usr/bin/env python3
"""Pinterest Trends source for the trend tracker (stdlib only, no login).

trends.pinterest.com is a client-rendered app; the page itself embeds no data. Its
JavaScript calls same-origin JSON endpoints that answer anonymously as long as the
`x-new-site: true` header is sent (found in the webapp bundles, module "Hg" URL builder):

    GET /latest_available_date/                         -> {"date": "YYYY-MM-DD"} (data lags ~3 days)
    GET /metrics/?terms=&country=&end_date=&days=365&aggregation=2&normalize_against_group=false&predicted_days=0
                                                        -> weekly interest per term + wow/mom/yoy growth
    GET /top_trends_filtered/?keywordsToInclude=&country=&endDate=&trendsPreset=1|3&lookbackWindow=2&numTermsToReturn=
                                                        -> top (1 = monthly) / growing (3) keywords containing the term
    GET /related_terms/?requestTerm=&country=&endDate=&aggregation=2&lookback=2&predictedDays=0
                                                        -> related keywords with their own weekly counts (no dates)
    GET /prefix_match/?query=&country=                  -> autocomplete variants (used when a term has no data)

Values are Pinterest's normalized search interest: 0-100 relative to the peak of the
requested 52-week window for that term and country (normalize_against_group=false).
They are stored as given; they rescale when the window moves, so `pin_series` keeps the
latest value per week and `pin_snapshots` keeps every run's whole series as JSON.

Only countries Pinterest Trends supports return data (US, CA, GB, FR, DE, ... ); niche
terms (e.g. "kunafa") can be absent from the index everywhere -> status "no_data".
Endpoints rate-limit with 429, so calls are paced and backed off.

Standalone smoke test against a scratch DB:

    uv run --python 3.12 --no-project python pinterest.py --db /private/tmp/claude-501/pin_test.db "dubai chocolate" pistachio
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SCHEMA = """
-- pinterest.py: Pinterest Trends (runs.tab = 'pinterest'). Values are Pinterest's
-- normalized weekly search interest, 0-100 relative to the term's peak in a 52-week window.
CREATE TABLE IF NOT EXISTS pin_series (
    term        TEXT NOT NULL,
    region      TEXT NOT NULL,              -- country code, e.g. US
    date        TEXT NOT NULL,              -- week ending (Saturday), YYYY-MM-DD
    count       INTEGER,                    -- "count" as returned (equals normalized today)
    normalized  INTEGER,                    -- "normalizedCount", 0-100 within the window
    run_id      INTEGER NOT NULL REFERENCES runs(id),   -- last run that saw this point
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (term, region, date)
);
CREATE TABLE IF NOT EXISTS pin_snapshots (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    region      TEXT NOT NULL,
    seen_at     TEXT NOT NULL,
    end_date    TEXT,                       -- latest week Pinterest had data for
    status      TEXT NOT NULL,              -- ok | no_data
    wow_change  REAL,                       -- Pinterest growth_rates, fractions (0.3 = +30%);
    mom_change  REAL,                       --   values >= 100 mean "new / from zero"
    yoy_change  REAL,
    n_points    INTEGER,
    last_value  INTEGER,
    peak_date   TEXT,
    series      TEXT,                       -- JSON [[date, normalized], ...] as seen this run
    PRIMARY KEY (run_id, term, region)
);
CREATE TABLE IF NOT EXISTS pin_keywords (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    term        TEXT NOT NULL,
    region      TEXT NOT NULL,
    source      TEXT NOT NULL,              -- top (monthly top) | growing | related | prefix
    keyword     TEXT NOT NULL,
    position    INTEGER NOT NULL,
    normalized  INTEGER,                    -- top/growing: normalizedCount of the latest week
    wow_change  REAL,
    mom_change  REAL,
    yoy_change  REAL,
    seasonality REAL,                       -- top/growing: seasonality_score 0-1
    counts      TEXT,                       -- related/prefix: JSON list of weekly values (no dates)
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, term, region, source, keyword)
);
CREATE INDEX IF NOT EXISTS pin_keywords_term ON pin_keywords(term, run_id);
"""

BASE = "https://trends.pinterest.com"
UA = "trend-research-script/0.1"
REGIONS = [r.strip().upper() for r in os.environ.get("PIN_REGIONS", "US,GB,FR,DE,CA").split(",") if r.strip()]
MIN_GAP = 2.5           # seconds between requests
BACKOFF = (10, 30, 60)  # seconds to wait after successive 429/5xx answers
N_KEYWORDS = 15
TIMEOUT = 30

_last_call = 0.0
_latest_date: str | None = None


class Unavailable(Exception):
    """Pinterest Trends refused anonymous access (login wall, 401/403, HTML instead of JSON)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get(path: str, params: dict | None = None):
    """GET a Trends JSON endpoint with pacing and 429 backoff. Returns parsed JSON, or None on 400."""
    global _last_call
    url = f"{BASE}/{path.strip('/')}/"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
        "x-new-site": "true",
        "Referer": f"{BASE}/",
    })
    for attempt in range(len(BACKOFF) + 1):
        wait = MIN_GAP - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                body = resp.read().decode("utf-8", "replace")
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise Unavailable(f"HTTP {exc.code} on /{path}/ (login or block)") from exc
            if exc.code == 400:
                return None  # unknown term / bad parameter combination; body is "[]"
            if exc.code == 429 or exc.code >= 500:
                if attempt < len(BACKOFF):
                    print(f"  pinterest: HTTP {exc.code}, waiting {BACKOFF[attempt]}s", file=sys.stderr, flush=True)
                    time.sleep(BACKOFF[attempt])
                    continue
            raise RuntimeError(f"pinterest /{path}/: HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            if attempt < len(BACKOFF):
                time.sleep(BACKOFF[attempt])
                continue
            raise RuntimeError(f"pinterest /{path}/: {exc.reason}") from exc
        if "json" not in ctype and body.lstrip()[:1] not in "[{":
            raise Unavailable(f"/{path}/ answered {ctype or 'non-JSON'} (login page?)")
        return json.loads(body)
    raise RuntimeError(f"pinterest /{path}/: gave up after retries")


def latest_date() -> str:
    global _latest_date
    if _latest_date is None:
        data = _get("latest_available_date")
        if not isinstance(data, dict) or not data.get("date"):
            raise Unavailable(f"latest_available_date returned {str(data)[:80]}")
        _latest_date = data["date"]
    return _latest_date


def _num(v):
    """growth fields come as plain numbers (metrics) or {"index", "value"} (top_trends_filtered)."""
    if isinstance(v, dict):
        v = v.get("value")
    return v if isinstance(v, (int, float)) else None


def _metrics(term: str, region: str, end: str) -> dict | None:
    data = _get("metrics", {
        "terms": term, "country": region, "end_date": end, "days": 365, "aggregation": 2,
        "normalize_against_group": "false", "predicted_days": 0,
    }) or []
    for row in data:
        if str(row.get("term", "")).lower() == term and row.get("counts"):
            return row
    return None


def _top(term: str, region: str, end: str, preset: int) -> list[dict]:
    data = _get("top_trends_filtered", {
        "lookbackWindow": 2, "endDate": end, "country": region, "trendsPreset": preset,
        "numTermsToReturn": N_KEYWORDS, "keywordsToInclude": term,
    })
    return (data or {}).get("values") or [] if isinstance(data, dict) else []


def _related(term: str, region: str, end: str) -> list[dict]:
    data = _get("related_terms", {
        "requestTerm": term, "country": region, "endDate": end, "aggregation": 2,
        "lookback": 2, "predictedDays": 0, "shouldMock": "false",
    })
    return data if isinstance(data, list) else []


def _prefix(term: str, region: str) -> list[dict]:
    data = _get("prefix_match", {"query": term, "country": region})
    return data if isinstance(data, list) else []


def _insert_keywords(con, run_id, term, region, source, rows, seen) -> int:
    n = 0
    for i, r in enumerate(rows[:N_KEYWORDS]):
        kw = r.get("term")
        if not kw:
            continue
        counts = r.get("counts") if isinstance(r.get("counts"), list) else None
        con.execute(
            "INSERT OR REPLACE INTO pin_keywords (run_id, term, region, source, keyword, position, normalized,"
            " wow_change, mom_change, yoy_change, seasonality, counts, seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, term, region, source, kw, i, r.get("normalizedCount"), _num(r.get("wow_change")),
             _num(r.get("mom_change")), _num(r.get("yoy_change")), r.get("seasonality_score"),
             json.dumps(counts) if counts and all(isinstance(c, (int, float)) for c in counts) else None, seen),
        )
        n += 1
    return n


def collect(con: sqlite3.Connection, term: str, run_id: int, seen_at: str) -> dict:
    """Weekly interest per region + top/growing/related keywords. Returns a small summary."""
    con.executescript(SCHEMA)
    t0 = time.monotonic()
    q = " ".join(term.lower().split())
    try:
        end = latest_date()
    except Unavailable as exc:
        return {"status": "unavailable", "reason": str(exc)}
    with_data, points, keywords = [], 0, 0
    try:
        for region in REGIONS:
            m = _metrics(q, region, end)
            if not m:
                con.execute(
                    "INSERT OR REPLACE INTO pin_snapshots (run_id, term, region, seen_at, end_date, status, n_points)"
                    " VALUES (?, ?, ?, ?, ?, 'no_data', 0)",
                    (run_id, term, region, seen_at, end),
                )
                print(f"  pinterest {region}: no data for {q!r}", file=sys.stderr, flush=True)
                continue
            counts = [c for c in m["counts"] if c.get("date")]
            for c in counts:
                con.execute(
                    "INSERT INTO pin_series (term, region, date, count, normalized, run_id, seen_at) VALUES (?,?,?,?,?,?,?)"
                    " ON CONFLICT (term, region, date) DO UPDATE SET count = excluded.count,"
                    " normalized = excluded.normalized, run_id = excluded.run_id, seen_at = excluded.seen_at",
                    (term, region, c["date"], c.get("count"), c.get("normalizedCount"), run_id, seen_at),
                )
            gr = m.get("growth_rates") or {}
            peak = max(counts, key=lambda c: c.get("normalizedCount") or 0) if counts else {}
            con.execute(
                "INSERT OR REPLACE INTO pin_snapshots (run_id, term, region, seen_at, end_date, status, wow_change,"
                " mom_change, yoy_change, n_points, last_value, peak_date, series)"
                " VALUES (?, ?, ?, ?, ?, 'ok', ?, ?, ?, ?, ?, ?, ?)",
                (run_id, term, region, seen_at, end, _num(gr.get("wow_change")), _num(gr.get("mom_change")),
                 _num(gr.get("yoy_change")), len(counts), counts[-1].get("normalizedCount") if counts else None,
                 peak.get("date"), json.dumps([[c["date"], c.get("normalizedCount")] for c in counts])),
            )
            with_data.append(region)
            points += len(counts)
            keywords += _insert_keywords(con, run_id, term, region, "top", _top(q, region, end, 1), seen_at)
            keywords += _insert_keywords(con, run_id, term, region, "growing", _top(q, region, end, 3), seen_at)
            keywords += _insert_keywords(con, run_id, term, region, "related", _related(q, region, end), seen_at)
            con.commit()
            print(f"  pinterest {region}: {len(counts)} weeks, last={counts[-1].get('normalizedCount')}",
                  file=sys.stderr, flush=True)
        if not with_data and REGIONS:
            # Not in Pinterest's index: keep the autocomplete variants that do exist.
            keywords += _insert_keywords(con, run_id, term, REGIONS[0], "prefix", _prefix(q, REGIONS[0]), seen_at)
    except Unavailable as exc:
        con.commit()
        return {"status": "unavailable", "reason": str(exc), "regions": with_data}
    con.commit()
    return {
        "status": "ok" if with_data else "no_data",
        "end_date": end,
        "regions": with_data,
        "points": points,
        "keywords": keywords,
        "seconds": round(time.monotonic() - t0, 1),
    }


# ---------------------------------------------------------------- report
def _pct(v) -> str:
    if v is None:
        return "n/a"
    if v >= 100:
        return "new"
    return f"{v * 100:+.0f}%"


def _direction(values: list[int]) -> str:
    """Last 4 weeks vs the 8 weeks before, and vs the first 4 weeks of the window (~1 year ago)."""
    vals = [v or 0 for v in values]
    if len(vals) < 12:
        return f"{len(vals)} weeks only"
    recent = sum(vals[-4:]) / 4
    before = sum(vals[-12:-4]) / 8
    year = sum(vals[:4]) / 4
    change = round((recent / before - 1) if before else (1.0 if recent else 0.0), 2)
    label = "rising" if change >= 0.15 else "falling" if change <= -0.15 else "flat"
    out = f"{label} {change * 100:+.0f}% (last 4 wk vs prior 8)"
    if len(vals) >= 50 and year:
        out += f", {(recent / year - 1) * 100:+.0f}% vs a year ago"
    return out


def report(con: sqlite3.Connection, term: str) -> list[str]:
    """Trend direction per region from the latest run, plus keywords."""
    try:
        last = con.execute("SELECT MAX(run_id) FROM pin_snapshots WHERE term = ?", (term,)).fetchone()[0]
    except sqlite3.OperationalError:
        return []
    if last is None:
        return []
    lines = []
    snaps = con.execute(
        "SELECT region, status, wow_change, mom_change, yoy_change, last_value, peak_date, series, end_date"
        " FROM pin_snapshots WHERE term = ? AND run_id = ? ORDER BY region",
        (term, last),
    ).fetchall()
    missing = [s[0] for s in snaps if s[1] != "ok"]
    for s in snaps:
        if s[1] != "ok":
            continue
        series = json.loads(s[7] or "[]")
        history = con.execute(
            "SELECT seen_at, last_value FROM pin_snapshots WHERE term = ? AND region = ? AND status = 'ok'"
            " ORDER BY run_id DESC LIMIT 2",
            (term, s[0]),
        ).fetchall()
        prev = f", previous run {history[1][1]}" if len(history) > 1 else ""
        lines.append(
            f"pinterest {s[0]}: {_direction([v for _, v in series])}; wow {_pct(s[2])} mom {_pct(s[3])}"
            f" yoy {_pct(s[4])}; now {s[5]}/100 (week {s[8]}{prev}), peak {s[6]}"
        )
    if missing:
        lines.append(f"pinterest no data in: {', '.join(missing)}")
    kws = con.execute(
        "SELECT region, source, keyword, mom_change FROM pin_keywords WHERE term = ? AND run_id = ?"
        " ORDER BY region, source, position",
        (term, last),
    ).fetchall()
    by: dict[tuple, list] = {}
    for region, source, kw, mom in kws:
        by.setdefault((source, region), []).append((kw, mom))
    for source, title in (("top", "top keywords"), ("growing", "growing keywords"),
                          ("related", "related"), ("prefix", "variants in index")):
        regions = [r for (src, r) in by if src == source]
        if not regions:
            continue
        region = "US" if "US" in regions else regions[0]
        items = by[(source, region)][:8]
        if source == "growing":
            text = ", ".join(f"{k} (mom {_pct(m)})" for k, m in items)
        else:
            text = ", ".join(k for k, _ in items if k.lower() != term.lower())
        if text:
            lines.append(f"pinterest {title} ({region}): {text}")
    return lines


def main() -> int:
    import argparse

    p = argparse.ArgumentParser(description="Pinterest Trends smoke test against a scratch DB")
    p.add_argument("--db", required=True)
    p.add_argument("--run-id", type=int, default=1)
    p.add_argument("terms", nargs="+")
    a = p.parse_args()
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for term in a.terms:
        t0 = time.monotonic()
        print(f"[{term}]", file=sys.stderr, flush=True)
        out = collect(con, term, a.run_id, now_iso())
        print(json.dumps(out), f"({time.monotonic() - t0:.0f}s)")
        for line in report(con, term):
            print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
