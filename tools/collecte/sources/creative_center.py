#!/usr/bin/env python3
"""TikTok Creative Center source for the trend tracker (stdlib only, anonymous).

Creative Center (ads.tiktok.com) moved to a new app in late 2026:

    old pages   /business/creativecenter/inspiration/popular/hashtag/pc/en   -> redirect to
    new pages   /creative/creativeCenter/trends/hashtag[/<hashtagID>]?period=7&region=US
    old API     /creative_radar_api/v1/popular_trend/hashtag/{list,detail}   -> {"code":0,"msg":"deprecated"}
    new API     /CreativeOne/KnowledgeAPI/GetHashtagList                     (POST JSON, no signature)
                /CreativeOne/Report/...                                      (videos tab, ads.us.tiktok.com)

The new API wants browser-like headers only (Origin/Referer ads.tiktok.com, "agw-js-conv: str" so
int64 ids come back as strings); no user-sign, no cookies. Logged out it serves only the top 3
hashtags per ranking (overall + per industry). Responses look like
    {"BaseResp": {"StatusCode": 0, ...}, "items": [...], "pagination": {...}}
with items {hashtagID, hashtagName, rankIndex, publishCnt, vv, industryIDs, popularityCurve
[{timestamp, value}], topCreators}; the detail adds ageProfile, representativeCountryProfile, videoList.
The hashtag detail is keyed by hashtagID (= the TikTok challenge id), not by name.

What is collected:
    collect_global  once per run: Food & Beverage ranking (industry 27000000000) + overall ranking
                    per country, last 7 days -> cc_trending (rank change vs the previous run).
    collect         per term: "dubai chocolate" -> #dubaichocolate -> hashtagID (from cc_hashtags,
                    filled by the trending lists, a best-effort TikTok tag lookup, or by hand) ->
                    detail per country -> cc_detail.

Nothing here is verified against a live response from the machine it was written on (ads.tiktok.com
did not resolve there), so every parser accepts both the new camelCase and the old snake_case
(__NEXT_DATA__) shapes, every attempt is logged in cc_fetches, and anything that does not answer
anonymously yields {"status": "unavailable", "reason": ...} instead of an exception.

Pin a hashtag id by hand when the lookup fails (find it in the Creative Center URL):

    INSERT OR REPLACE INTO cc_hashtags (hashtag, hashtag_id, source, first_seen, last_seen)
    VALUES ('dubaichocolate', '<id>', 'manual', datetime('now'), datetime('now'));

Standalone smoke test against a scratch DB:

    uv run --python 3.12 --no-project python creative_center.py --db /private/tmp/cc_test.db --global \
        "dubai chocolate" pistachio kunafa
"""

from __future__ import annotations

import gzip
import json
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SCHEMA = """
-- creative_center.py: hashtag name -> Creative Center hashtagID (= TikTok challenge id)
CREATE TABLE IF NOT EXISTS cc_hashtags (
    hashtag      TEXT PRIMARY KEY,          -- lower-cased, no '#'
    hashtag_id   TEXT NOT NULL,
    source       TEXT NOT NULL,             -- trending | detail | tiktok_tag | manual
    industry_ids TEXT,                      -- JSON list
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);
-- one row per hashtag per ranking per country per run (collect_global)
CREATE TABLE IF NOT EXISTS cc_trending (
    run_id       INTEGER NOT NULL,
    seen_at      TEXT NOT NULL,
    country      TEXT NOT NULL,
    period       INTEGER NOT NULL,          -- days
    ranking      TEXT NOT NULL,             -- food_beverage | all
    rank         INTEGER NOT NULL,
    hashtag      TEXT NOT NULL,
    hashtag_id   TEXT,
    posts        INTEGER,                   -- posts in the period
    views        INTEGER,                   -- video views in the period
    rank_diff    INTEGER,                   -- as given by TikTok (rarely present now)
    prev_rank    INTEGER,                   -- rank in the previous run of this ranking, NULL = new entry
    industry_ids TEXT,                      -- JSON list
    curve        TEXT,                      -- JSON [[date, value]], popularity over the period
    PRIMARY KEY (run_id, country, period, ranking, hashtag)
);
CREATE INDEX IF NOT EXISTS cc_trending_tag ON cc_trending(hashtag, country);
-- hashtag detail per tracked term (collect)
CREATE TABLE IF NOT EXISTS cc_detail (
    run_id          INTEGER NOT NULL,
    term            TEXT NOT NULL,
    seen_at         TEXT NOT NULL,
    hashtag         TEXT NOT NULL,
    hashtag_id      TEXT NOT NULL,
    country         TEXT NOT NULL,
    period          INTEGER NOT NULL,
    posts           INTEGER,                -- in the period
    views           INTEGER,                -- in the period
    posts_all       INTEGER,                -- all time, when given
    views_all       INTEGER,
    curve           TEXT,                   -- JSON [[date, value]]
    top_countries   TEXT,                   -- JSON [{"country", "score"}]
    ages            TEXT,                   -- JSON [{"age", "pct"}]
    interests       TEXT,                   -- JSON [{"interest", "score"}]
    related         TEXT,                   -- JSON list of related hashtag names
    industry_ids    TEXT,                   -- JSON list
    video_ids       TEXT,                   -- JSON list of TikTok item ids shown on the page
    PRIMARY KEY (run_id, hashtag_id, country, period)
);
CREATE INDEX IF NOT EXISTS cc_detail_term ON cc_detail(term, seen_at);
-- every request attempt, so "unavailable" is explainable later
CREATE TABLE IF NOT EXISTS cc_fetches (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL,
    seen_at     TEXT NOT NULL,
    scope       TEXT NOT NULL,              -- term | global
    term        TEXT,
    country     TEXT,
    target      TEXT NOT NULL,              -- endpoint or page path
    status      TEXT NOT NULL,              -- ok | unavailable | error
    n_items     INTEGER,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS cc_fetches_term ON cc_fetches(term, seen_at);
"""

HOSTS = ["ads.tiktok.com", "ads.us.tiktok.com"]
ORIGIN = "https://ads.tiktok.com"
LIST_PATHS = ["/CreativeOne/KnowledgeAPI/GetHashtagList"]
DETAIL_PATHS = ["/CreativeOne/KnowledgeAPI/GetHashtagDetail", "/CreativeOne/KnowledgeAPI/GetHashtagAnalytics"]
LIST_PAGE = "/creative/creativeCenter/trends/hashtag"
DETAIL_PAGE = "/creative/creativeCenter/trends/hashtag/{id}"
TAG_LOOKUP = "https://www.tiktok.com/api/challenge/detail/?challengeName={name}"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
# Creative Center has no "worldwide" for hashtag analytics any more; a country is required.
COUNTRIES = [c.strip().upper() for c in os.environ.get("CC_COUNTRIES", "US,GB,FR,DE,AE,TR").split(",") if c.strip()]
PERIOD = 7                                  # 7 | 30 | 90 (120 is mapped to 90 by TikTok)
FOOD_BEVERAGE = "27000000000"
LIMIT = 20                                  # max page size; logged out TikTok returns ~3
MIN_INTERVAL = 1.6                          # polite gap between requests (seconds)
TIMEOUT = 20

_last_request = 0.0
_reachable: dict[str, str | None] = {}      # host -> None if it resolves, else the error


class CCError(Exception):
    pass


class Unavailable(CCError):
    """The data is not reachable anonymously (DNS, bot wall, deprecated endpoint, login needed)."""


# ---------------------------------------------------------------- http
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve(host: str) -> str | None:
    if host not in _reachable:
        try:
            socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            _reachable[host] = None
        except OSError as e:
            _reachable[host] = f"{host} does not resolve ({e.strerror or e})"
    return _reachable[host]


def _hosts() -> list[str]:
    ok = [h for h in HOSTS if _resolve(h) is None]
    if not ok:
        raise Unavailable("; ".join(_reachable[h] for h in HOSTS))
    return ok


def _pace() -> None:
    global _last_request
    wait = _last_request + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()


def _http(url: str, body: dict | None = None, accept: str = "application/json") -> tuple[str, str]:
    """Returns (content_type, text). Raises Unavailable for anything that is not a 2xx answer."""
    headers = {
        "User-Agent": UA,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
        "Origin": ORIGIN,
        "Referer": ORIGIN + LIST_PAGE,
        "agw-js-conv": "str",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    _pace()
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.headers.get("Content-Type", ""), raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Unavailable(f"HTTP {e.code} from {urllib.parse.urlsplit(url).path}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Unavailable(f"{urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}") from None


def _unwrap(obj) -> dict:
    """Peel {"code","msg","data"} wrappers and check BaseResp; returns the payload dict."""
    if not isinstance(obj, dict):
        raise Unavailable("unexpected JSON shape")
    msg = str(obj.get("msg") or obj.get("message") or "")
    if msg.lower() == "deprecated":
        raise Unavailable("endpoint answers 'deprecated'")
    if "BaseResp" not in obj and isinstance(obj.get("data"), dict):
        if obj.get("code") not in (None, 0, "0"):
            raise Unavailable(f"code {obj.get('code')}: {msg or 'error'}")
        obj = obj["data"]
    base = obj.get("BaseResp") or obj.get("baseResp") or {}
    code = base.get("StatusCode", base.get("statusCode", 0))
    if code not in (0, "0", None):
        raise Unavailable(f"BaseResp {code}: {base.get('StatusMessage') or base.get('statusMessage') or ''}".strip())
    return obj


def _api(path: str, params: dict) -> dict:
    """POST JSON first (what the page does), then GET with a query string. First usable answer wins."""
    errors = []
    for host in _hosts():
        base = f"https://{host}{path}"
        for body, url in ((params, base), (None, base + "?" + urllib.parse.urlencode(
                {k: (",".join(v) if isinstance(v, list) else v) for k, v in params.items()}))):
            try:
                ctype, text = _http(url, body)
                if not text.lstrip().startswith(("{", "[")):
                    raise Unavailable(f"non-JSON answer ({ctype or 'no content-type'}), likely a bot wall")
                return _unwrap(json.loads(text))
            except Unavailable as e:
                errors.append(f"{host}{' POST' if body else ' GET'}: {e}")
                if "HTTP 404" in str(e) or "does not resolve" in str(e):
                    break                    # no point in the GET variant
            except json.JSONDecodeError:
                errors.append(f"{host}: invalid JSON")
    raise Unavailable(" | ".join(errors) or "no host")


EMBED_RES = [
    re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S),
    re.compile(r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.S),
    re.compile(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.S),
    re.compile(r'window\.__INIT_PROPS__\s*=\s*(\{.*?\})\s*;?\s*</script>', re.S),
]


def _page_items(path: str, query: dict) -> list[dict]:
    """Fallback: hashtag objects embedded in the server-rendered page (new app or old __NEXT_DATA__)."""
    host = _hosts()[0]
    _, html = _http(f"https://{host}{path}?{urllib.parse.urlencode(query)}", accept="text/html")
    found: list[dict] = []
    for rx in EMBED_RES:
        for m in rx.finditer(html):
            try:
                found.extend(_walk_hashtags(json.loads(m.group(1))))
            except json.JSONDecodeError:
                continue
    if not found:
        raise Unavailable(f"page {path} has no embedded hashtag data (client-rendered)")
    return found


def _walk_hashtags(obj) -> list[dict]:
    out = []
    if isinstance(obj, dict):
        if _pick(obj, "hashtagID", "hashtag_id", "hashtagId") and _pick(obj, "hashtagName", "hashtag_name", "hashtag"):
            out.append(obj)
        else:
            for v in obj.values():
                out.extend(_walk_hashtags(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_walk_hashtags(v))
    return out


# ---------------------------------------------------------------- parsing
def _pick(d: dict, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return None


def _int(v) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _day(ts) -> str:
    n = _int(ts)
    if n is None:
        return str(ts)[:10]
    if n > 10**11:
        n //= 1000
    return datetime.fromtimestamp(n, timezone.utc).strftime("%Y-%m-%d")


def hashtag_for(term: str) -> str:
    """"dubai chocolate" -> "dubaichocolate" (TikTok hashtags drop spaces and punctuation)."""
    return re.sub(r"[^\w]", "", term.lower().lstrip("#"))


def _norm(d: dict) -> dict:
    """One hashtag object, new camelCase or old snake_case, to a flat dict."""
    name = str(_pick(d, "hashtagName", "hashtag_name", "hashtag") or "").lstrip("#").lower()
    curve = [[_day(_pick(p, "timestamp", "time", "date")), _pick(p, "value", "popularity")]
             for p in (_pick(d, "popularityCurve", "trend", "popularity_curve") or []) if isinstance(p, dict)]
    inds = _pick(d, "industryIDs", "industryIds", "industry_ids")
    if inds is None and isinstance(d.get("industry_info"), dict):
        inds = [d["industry_info"].get("id")]
    countries = []
    for c in _pick(d, "representativeCountryProfile", "audience_countries", "countryProfile") or []:
        info = c.get("country_info") or {}
        countries.append({"country": _pick(c, "countryCode", "country_code") or info.get("id") or info.get("value"),
                          "score": _pick(c, "countryTgiScore", "score", "value")})
    ages = [{"age": _pick(a, "ageLevel", "age_level"), "pct": _pick(a, "vvPercent", "score", "value")}
            for a in _pick(d, "ageProfile", "audience_ages") or []]
    interests = []
    for i in _pick(d, "interestProfile", "audience_interests") or []:
        info = i.get("interest_info") or {}
        interests.append({"interest": _pick(i, "interestName", "interest") or info.get("value"),
                          "score": _pick(i, "score", "value")})
    related = [str(_pick(r, "hashtagName", "hashtag_name") or "").lstrip("#").lower() if isinstance(r, dict) else str(r)
               for r in _pick(d, "relatedHashtags", "related_hashtags") or []]
    videos = [str(_pick(v, "itemID", "item_id", "vid")) for v in _pick(d, "videoList", "related_items") or []
              if isinstance(v, dict)]
    return {
        "hashtag": name,
        "hashtag_id": str(_pick(d, "hashtagID", "hashtag_id", "hashtagId") or "") or None,
        "rank": _int(_pick(d, "rankIndex", "rank")),
        "rank_diff": _int(_pick(d, "rankDiff", "rank_diff")),
        "posts": _int(_pick(d, "publishCnt", "publish_cnt", "postCount", "posts")),
        "views": _int(_pick(d, "vv", "video_views", "videoViews", "views")),
        "posts_all": _int(_pick(d, "publishCntAll", "publish_cnt_all")),
        "views_all": _int(_pick(d, "vvAll", "video_views_all")),
        "industry_ids": [str(i) for i in inds or [] if i],
        "curve": curve,
        "top_countries": countries,
        "ages": ages,
        "interests": interests,
        "related": [r for r in related if r],
        "video_ids": videos,
    }


# ---------------------------------------------------------------- store helpers
def _log(con, run_id, seen_at, scope, term, country, target, status, n_items=None, error=None) -> None:
    con.execute("INSERT INTO cc_fetches (run_id, seen_at, scope, term, country, target, status, n_items, error)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, seen_at, scope, term, country, target, status, n_items, error))


def _remember(con, name: str, hid: str | None, source: str, seen_at: str, inds: list | None = None) -> None:
    if not name or not hid:
        return
    con.execute(
        """INSERT INTO cc_hashtags (hashtag, hashtag_id, source, industry_ids, first_seen, last_seen)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(hashtag) DO UPDATE SET last_seen = excluded.last_seen,
               industry_ids = COALESCE(excluded.industry_ids, cc_hashtags.industry_ids),
               hashtag_id = CASE WHEN cc_hashtags.source = 'manual' THEN cc_hashtags.hashtag_id
                                 ELSE excluded.hashtag_id END""",
        (name, hid, source, json.dumps(inds) if inds else None, seen_at, seen_at))


def _tag_lookup(name: str) -> str:
    """Best effort: TikTok's web tag endpoint gives the challenge id (= Creative Center hashtagID).
    Often empty without a browser session; failure just means 'no id'."""
    _pace()
    req = urllib.request.Request(TAG_LOOKUP.format(name=urllib.parse.quote(name)),
                                 headers={"User-Agent": UA, "Accept": "application/json",
                                          "Referer": f"https://www.tiktok.com/tag/{name}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            text = r.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Unavailable(f"tiktok tag lookup: {getattr(e, 'reason', e)}") from None
    try:
        ch = (json.loads(text).get("challengeInfo") or {}).get("challenge") or {}
    except (json.JSONDecodeError, AttributeError):
        raise Unavailable("tiktok tag lookup: empty or non-JSON answer (needs a browser session)") from None
    if not ch.get("id"):
        raise Unavailable("tiktok tag lookup: no challenge id in answer")
    return str(ch["id"])


# ---------------------------------------------------------------- collect
def collect_global(con: sqlite3.Connection, run_id: int, seen_at: str) -> dict:
    """Trending hashtags per country, last PERIOD days: the Food & Beverage ranking plus the overall
    ranking (kept for its F&B-tagged rows and for resolving hashtag ids)."""
    con.executescript(SCHEMA)
    try:
        _hosts()
    except Unavailable as e:
        _log(con, run_id, seen_at, "global", None, None, "dns", "unavailable", error=str(e))
        con.commit()
        return {"status": "unavailable", "reason": str(e)}

    rows, ok_countries, errors, via = 0, [], [], set()
    for country in COUNTRIES:
        got_any = False
        for ranking, industry in (("food_beverage", FOOD_BEVERAGE), ("all", None)):
            params = {"countryCode": country, "timeRange": PERIOD, "page": 1, "limit": LIMIT}
            if industry:
                params["industryIDs"] = [industry]
            items, target = None, LIST_PATHS[0]
            try:
                for path in LIST_PATHS:
                    target = path
                    try:
                        payload = _api(path, params)
                        items = payload.get("items") or payload.get("list") or _walk_hashtags(payload)
                        break
                    except Unavailable as e:
                        last = e
                if items is None:
                    target = LIST_PAGE
                    q = {"countryCode": country, "period": PERIOD, "region": country}
                    if industry:
                        q["industry"] = industry
                    try:
                        items = _page_items(LIST_PAGE, q)
                    except Unavailable as e2:
                        raise Unavailable(f"{last} || page: {e2}") from None
            except Unavailable as e:
                _log(con, run_id, seen_at, "global", None, country, target, "unavailable", error=str(e))
                errors.append(f"{country}/{ranking}: {e}")
                continue
            norm = [_norm(i) for i in items]
            norm = [n for n in norm if n["hashtag"]]
            if ranking == "all":
                pass                         # whole overall list; report filters by industry
            elif norm and not any(FOOD_BEVERAGE in n["industry_ids"] for n in norm) and \
                    any(n["industry_ids"] for n in norm):
                # filter ignored by the server: keep only what is tagged F&B
                norm = [n for n in norm if FOOD_BEVERAGE in n["industry_ids"]]
            for pos, n in enumerate(norm, 1):
                rank = n["rank"] or pos
                prev = con.execute(
                    """SELECT rank FROM cc_trending WHERE country = ? AND period = ? AND ranking = ? AND hashtag = ?
                       AND run_id = (SELECT MAX(run_id) FROM cc_trending WHERE country = ? AND period = ?
                                     AND ranking = ? AND run_id < ?)""",
                    (country, PERIOD, ranking, n["hashtag"], country, PERIOD, ranking, run_id)).fetchone()
                con.execute(
                    "INSERT OR REPLACE INTO cc_trending VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, seen_at, country, PERIOD, ranking, rank, n["hashtag"], n["hashtag_id"], n["posts"],
                     n["views"], n["rank_diff"], prev[0] if prev else None, json.dumps(n["industry_ids"]),
                     json.dumps(n["curve"]) if n["curve"] else None))
                _remember(con, n["hashtag"], n["hashtag_id"], "trending", seen_at, n["industry_ids"])
            rows += len(norm)
            got_any = True
            via.add(target)
            _log(con, run_id, seen_at, "global", None, country, target, "ok", n_items=len(norm))
        if got_any:
            ok_countries.append(country)
        con.commit()

    if not ok_countries:
        return {"status": "unavailable", "reason": errors[0] if errors else "no data", "errors": len(errors)}
    out = {"status": "ok", "countries": ok_countries, "rows": rows, "period": PERIOD, "via": sorted(via)}
    if errors:
        out["errors"] = errors[:4]
    return out


def collect(con: sqlite3.Connection, term: str, run_id: int, seen_at: str) -> dict:
    """Hashtag detail (posts, views, popularity curve, audience) for the term's hashtag, per country."""
    con.executescript(SCHEMA)
    name = hashtag_for(term)
    if not name:
        return {"status": "unavailable", "reason": f"term {term!r} gives no hashtag"}
    try:
        _hosts()
    except Unavailable as e:
        _log(con, run_id, seen_at, "term", term, None, "dns", "unavailable", error=str(e))
        con.commit()
        return {"status": "unavailable", "hashtag": name, "reason": str(e)}

    row = con.execute("SELECT hashtag_id FROM cc_hashtags WHERE hashtag = ?", (name,)).fetchone()
    hid = row[0] if row else None
    if not hid:
        try:
            hid = _tag_lookup(name)
            _remember(con, name, hid, "tiktok_tag", seen_at)
            _log(con, run_id, seen_at, "term", term, None, "tiktok_tag", "ok", n_items=1)
        except Unavailable as e:
            reason = (f"no hashtag id for #{name}: not in Creative Center trending lists yet and {e};"
                      " pin one in cc_hashtags (source='manual')")
            _log(con, run_id, seen_at, "term", term, None, "tiktok_tag", "unavailable", error=str(e))
            con.commit()
            return {"status": "unavailable", "hashtag": name, "reason": reason}

    done, errors, views = [], [], {}
    for country in COUNTRIES:
        params = {"hashtagID": hid, "countryCode": country, "timeRange": PERIOD}
        item, target, err = None, DETAIL_PATHS[0], None
        for path in DETAIL_PATHS:
            target = path
            try:
                payload = _api(path, params)
                found = _walk_hashtags(payload)
                item = found[0] if found else payload
                break
            except Unavailable as e:
                err = e
                if "HTTP 404" not in str(e):
                    break
        if item is None:
            target = DETAIL_PAGE.format(id=hid)
            try:
                found = [f for f in _page_items(target, {"period": PERIOD, "region": country})
                         if str(_pick(f, "hashtagID", "hashtag_id", "hashtagId")) == hid]
                item = found[0] if found else None
                if item is None:
                    raise Unavailable("page has hashtag data but not this hashtag")
            except Unavailable as e2:
                msg = f"{err} || page: {e2}"
                _log(con, run_id, seen_at, "term", term, country, target, "unavailable", error=msg)
                errors.append(f"{country}: {msg}")
                if len(errors) == 2 and not done:
                    break                    # same failure everywhere; stop hammering
                continue
        n = _norm(item)
        if n["hashtag_id"] and n["hashtag_id"] != hid:
            errors.append(f"{country}: answer was for id {n['hashtag_id']}, not {hid}")
            continue
        con.execute(
            "INSERT OR REPLACE INTO cc_detail VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, term, seen_at, name, hid, country, PERIOD, n["posts"], n["views"], n["posts_all"],
             n["views_all"], json.dumps(n["curve"]), json.dumps(n["top_countries"]), json.dumps(n["ages"]),
             json.dumps(n["interests"]), json.dumps(n["related"]), json.dumps(n["industry_ids"]),
             json.dumps(n["video_ids"])))
        _remember(con, name, hid, "detail", seen_at, n["industry_ids"])
        _log(con, run_id, seen_at, "term", term, country, target, "ok", n_items=1)
        done.append(country)
        views[country] = n["views"]
    con.commit()

    if not done:
        return {"status": "unavailable", "hashtag": name, "hashtag_id": hid,
                "reason": errors[0] if errors else "no data"}
    out = {"status": "ok", "hashtag": name, "hashtag_id": hid, "countries": done, "views": views}
    if errors:
        out["errors"] = errors[:3]
    return out


# ---------------------------------------------------------------- report
def _fmt(n) -> str:
    if n is None:
        return "?"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div:
            return f"{n / div:.1f}{suf}"
    return str(n)


def _curve_word(curve: list) -> str:
    vals = [float(v) for _, v in curve if v is not None]
    if len(vals) < 2:
        return ""
    half = max(1, len(vals) // 2)
    a, b = sum(vals[:half]) / half, sum(vals[-half:]) / half
    peak_day = curve[max(range(len(vals)), key=lambda i: vals[i])][0]
    if a == 0:
        word = "rising" if b > 0 else "flat"
    else:
        ch = (b - a) / a
        word = "rising" if ch > 0.15 else "falling" if ch < -0.15 else "flat"
    return f"curve {word} (peak {peak_day})"


def _has(con, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def report(con: sqlite3.Connection, term: str) -> list[str]:
    if not _has(con, "cc_detail"):
        return []
    lines: list[str] = []
    name = hashtag_for(term)
    rid = con.execute("SELECT MAX(run_id) FROM cc_detail WHERE term = ?", (term,)).fetchone()[0]
    if rid is not None:
        rows = con.execute(
            "SELECT country, posts, views, curve, top_countries, ages, related, seen_at FROM cc_detail"
            " WHERE term = ? AND run_id = ? ORDER BY views IS NULL, views DESC", (term, rid)).fetchall()
        parts = []
        for r in rows:
            prev = con.execute(
                "SELECT views, posts FROM cc_detail WHERE term = ? AND country = ? AND run_id < ?"
                " ORDER BY run_id DESC LIMIT 1", (term, r[0], rid)).fetchone()
            delta = ""
            if prev and prev[0] is not None and r[2] is not None:
                delta = f" ({'+' if r[2] >= prev[0] else ''}{_fmt(r[2] - prev[0])} views vs last run)"
            cw = _curve_word(json.loads(r[3] or "[]"))
            parts.append(f"{r[0]} {_fmt(r[1])} posts / {_fmt(r[2])} views{delta}{', ' + cw if cw else ''}")
        lines.append(f"   creative center #{name} ({PERIOD}d, {rows[0][7][:10]}): " + "; ".join(parts))
        top = json.loads(rows[0][4] or "[]")
        if top:
            lines.append("   cc audience countries: " + ", ".join(f"{c['country']} {c['score']}" for c in top[:5]))
        ages = json.loads(rows[0][5] or "[]")
        if ages:
            lines.append("   cc audience ages: " + ", ".join(f"{a['age']} {a['pct']}" for a in ages))
        rel = json.loads(rows[0][6] or "[]")
        if rel:
            lines.append("   cc related hashtags: " + ", ".join(f"#{h}" for h in rel[:8]))
    else:
        last = con.execute("SELECT error FROM cc_fetches WHERE term = ? ORDER BY id DESC LIMIT 1", (term,)).fetchone()
        if last and last[0]:
            lines.append(f"   creative center #{name}: unavailable ({last[0][:140]})")
    if _has(con, "cc_trending"):
        ranked = con.execute(
            """SELECT country, ranking, rank FROM cc_trending t WHERE hashtag = ?
               AND run_id = (SELECT MAX(run_id) FROM cc_trending WHERE country = t.country AND ranking = t.ranking)
               ORDER BY ranking DESC, rank""", (name,)).fetchall()
        if ranked:
            lines.append("   cc trending: " + ", ".join(
                f"{c} #{rk} ({'F&B' if rg == 'food_beverage' else 'overall'})" for c, rg, rk in ranked))
    return lines


def report_global(con: sqlite3.Connection, n: int = 5) -> list[str]:
    if not _has(con, "cc_trending"):
        return []
    lines: list[str] = []
    for (country,) in con.execute("SELECT DISTINCT country FROM cc_trending ORDER BY country").fetchall():
        rid = con.execute("SELECT MAX(run_id) FROM cc_trending WHERE country = ?", (country,)).fetchone()[0]
        rows = con.execute(
            "SELECT hashtag, rank, prev_rank, rank_diff, posts, views, curve, ranking FROM cc_trending"
            " WHERE country = ? AND run_id = ? AND (ranking = 'food_beverage' OR industry_ids LIKE ?)"
            " ORDER BY ranking DESC, rank", (country, rid, f'%"{FOOD_BEVERAGE}"%')).fetchall()
        seen, items = set(), []
        for h, rank, prev, diff, posts, views, curve, ranking in rows:
            if h in seen:
                continue
            seen.add(h)
            if prev is None:
                move = "new"
            elif prev != rank:
                move = f"{'up' if prev > rank else 'down'} {abs(prev - rank)}"
            elif diff:
                move = f"{'up' if diff > 0 else 'down'} {abs(diff)}"
            else:
                move = "="
            cw = _curve_word(json.loads(curve or "[]"))
            items.append(f"{rank}. #{h} ({move}, {_fmt(posts)} posts, {_fmt(views)} views"
                         f"{', ' + cw.split(' (')[0] if cw else ''})")
        if items:
            lines.append(f"   cc F&B trending {country} ({PERIOD}d): " + "; ".join(items[:n]))
    if not lines:
        last = con.execute("SELECT error FROM cc_fetches WHERE scope = 'global' ORDER BY id DESC LIMIT 1").fetchone()
        if last and last[0]:
            lines.append(f"   creative center trending: unavailable ({last[0][:140]})")
    return lines


# ---------------------------------------------------------------- cli (smoke test)
def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Collect TikTok Creative Center hashtag data into a scratch SQLite DB.")
    ap.add_argument("--db", required=True)
    ap.add_argument("--run-id", type=int, default=1)
    ap.add_argument("--global", dest="glob", action="store_true", help="also collect the trending F&B lists")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("terms", nargs="*")
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db)
    con.executescript(SCHEMA)
    t0 = time.monotonic()
    if a.glob:
        print("== global")
        if not a.report_only:
            print("  ", json.dumps(collect_global(con, a.run_id, _now())))
        for line in report_global(con):
            print(line)
    for term in a.terms:
        print(f"== {term}")
        if not a.report_only:
            print("  ", json.dumps(collect(con, term, a.run_id, _now())))
        for line in report(con, term):
            print(line)
    print(f"({time.monotonic() - t0:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
