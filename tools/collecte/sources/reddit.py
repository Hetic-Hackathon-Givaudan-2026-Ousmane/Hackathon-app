#!/usr/bin/env python3
"""Reddit source for the trend tracker (stdlib only).

Per term: search recent posts across all of Reddit, keep score / comment counts over
time, and read the top comments of the highest-scoring posts (flavour language such as
"too sweet", "tastes like ...").

    GET /search.json?q=<term>&sort=new&t=week&limit=100   (up to NEW_PAGES pages via `after`)
    GET /search.json?q=<term>&sort=top&t=week&limit=100
    GET /comments/<id>.json?limit=50&sort=top              (top COMMENT_POSTS posts by score)

Two access modes, picked automatically:

  * anonymous  - https://www.reddit.com/*.json, generic User-Agent, ~10 requests/min.
                 Reddit answers 403 "blocked by network security" from some networks
                 (it did from the machine this was written on, Dec 2026); collect() then
                 returns {"status": "unavailable", ...} instead of raising.
  * app-only OAuth - if REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET are set (a "script" or
                 "web" app created by the user at https://www.reddit.com/prefs/apps), a
                 client_credentials token is requested and https://oauth.reddit.com is
                 used with the same paths (~100 requests/min). No user login involved.

Multi-word terms are searched as an exact phrase ("dubai chocolate").

Standalone smoke test against a scratch DB:

    uv run --python 3.12 --no-project python reddit.py --db /private/tmp/claude-501/rd_test.db "dubai chocolate" pistachio
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone

SCHEMA = """
-- reddit.py: Reddit search (runs.tab = 'reddit').
CREATE TABLE IF NOT EXISTS rd_posts (
    id            TEXT PRIMARY KEY,         -- base36 post id (without t3_)
    subreddit     TEXT NOT NULL,
    title         TEXT NOT NULL,
    selftext      TEXT,                     -- first 600 chars
    score         INTEGER,                  -- latest seen
    num_comments  INTEGER,                  -- latest seen
    upvote_ratio  REAL,
    created_utc   INTEGER NOT NULL,
    permalink     TEXT NOT NULL,            -- https://www.reddit.com/r/.../comments/...
    url           TEXT,                     -- link target (image, article, or the post itself)
    over_18       INTEGER,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    run_id        INTEGER NOT NULL REFERENCES runs(id)   -- last run that saw it
);
CREATE TABLE IF NOT EXISTS rd_post_terms (
    term          TEXT NOT NULL,
    post_id       TEXT NOT NULL REFERENCES rd_posts(id),
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    sorts         TEXT NOT NULL,            -- "new", "top" or "new,top"
    position      INTEGER,                  -- best rank in the result lists
    seen_at       TEXT NOT NULL,
    PRIMARY KEY (term, post_id, run_id)
);
CREATE INDEX IF NOT EXISTS rd_post_terms_run ON rd_post_terms(term, run_id);
CREATE TABLE IF NOT EXISTS rd_post_stats (
    post_id       TEXT NOT NULL REFERENCES rd_posts(id),
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    seen_at       TEXT NOT NULL,
    score         INTEGER,
    num_comments  INTEGER,
    PRIMARY KEY (post_id, run_id)
);
CREATE TABLE IF NOT EXISTS rd_comments (
    id            TEXT PRIMARY KEY,         -- base36 comment id (without t1_)
    post_id       TEXT NOT NULL REFERENCES rd_posts(id),
    body          TEXT NOT NULL,
    score         INTEGER,                  -- latest seen
    created_utc   INTEGER,
    depth         INTEGER NOT NULL,         -- 0 = top-level
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    run_id        INTEGER NOT NULL REFERENCES runs(id)
);
CREATE INDEX IF NOT EXISTS rd_comments_post ON rd_comments(post_id);
CREATE TABLE IF NOT EXISTS rd_term_stats (
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    term          TEXT NOT NULL,
    seen_at       TEXT NOT NULL,
    mode          TEXT,                     -- anonymous | oauth
    n_posts       INTEGER,                  -- distinct posts from the past week
    posts_per_day TEXT,                     -- JSON {"YYYY-MM-DD": n} by created_utc (UTC)
    subreddits    TEXT,                     -- JSON [[subreddit, n], ...] most common first
    n_comments    INTEGER,                  -- comments stored this run
    PRIMARY KEY (run_id, term)
);
"""

UA = "trend-research-script/0.1"
WWW = "https://www.reddit.com"
OAUTH = "https://oauth.reddit.com"
NEW_PAGES = 3          # sort=new pages of 100 (stops early when the week is exhausted)
COMMENT_POSTS = 5      # fetch comments for this many top posts by score
COMMENT_LIMIT = 50
SNIPPET = 600
TIMEOUT = 30

_gap = 6.5             # seconds between calls; 0.7 with OAuth
_last_call = 0.0
_token: tuple[str, float] | None = None   # (bearer token, expiry monotonic)


class Unavailable(Exception):
    """Reddit refused access (403 block, login redirect, rate budget exhausted)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _mode() -> str:
    return "oauth" if os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET") else "anonymous"


def _oauth_token() -> str:
    global _token, _gap
    if _token and _token[1] > time.monotonic() + 60:
        return _token[0]
    cid, secret = os.environ["REDDIT_CLIENT_ID"], os.environ["REDDIT_CLIENT_SECRET"]
    req = urllib.request.Request(
        f"{WWW}/api/v1/access_token",
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
        headers={
            "User-Agent": UA,
            "Authorization": "Basic " + base64.b64encode(f"{cid}:{secret}".encode()).decode(),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise Unavailable(f"OAuth token request failed: HTTP {exc.code}") from exc
    if "access_token" not in data:
        raise Unavailable(f"OAuth token request failed: {data.get('error', data)}")
    _token = (data["access_token"], time.monotonic() + float(data.get("expires_in", 3600)))
    _gap = 0.7
    return _token[0]


def _get(path: str, params: dict) -> dict | list:
    """GET a Reddit listing with pacing, rate-limit headers and 429 backoff."""
    global _last_call
    params = {**params, "raw_json": 1}
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if _mode() == "oauth":
        headers["Authorization"] = f"bearer {_oauth_token()}"
        url = f"{OAUTH}{path}?{urllib.parse.urlencode(params)}"
    else:
        url = f"{WWW}{path}.json?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(4):
        wait = _gap - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                body = resp.read()
                final_url = resp.geturl()
                remaining = resp.headers.get("x-ratelimit-remaining")
                reset = resp.headers.get("x-ratelimit-reset")
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                text = exc.read().decode("utf-8", "replace")
                why = "blocked by network security" if "network security" in text else "forbidden"
                raise Unavailable(f"HTTP 403 ({why}) on {path}") from exc
            if exc.code == 429 or exc.code >= 500:
                reset = exc.headers.get("x-ratelimit-reset") if exc.headers else None
                pause = max(float(reset or 0) + 1, (15, 45, 90)[min(attempt, 2)])
                if attempt < 3:
                    print(f"  reddit: HTTP {exc.code}, waiting {pause:.0f}s", file=sys.stderr, flush=True)
                    time.sleep(pause)
                    continue
                if exc.code == 429:
                    raise Unavailable(f"rate limited (429) on {path} after retries") from exc
            raise RuntimeError(f"reddit {path}: HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            if attempt < 3:
                time.sleep(10)
                continue
            raise RuntimeError(f"reddit {path}: {exc.reason}") from exc
        if "/login" in final_url:
            raise Unavailable(f"redirected to login on {path}")
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise Unavailable(f"non-JSON answer on {path} (block page?)") from exc
        if remaining is not None and float(remaining) < 1 and reset:
            time.sleep(float(reset) + 1)
        return data
    raise RuntimeError(f"reddit {path}: gave up after retries")


def _query(term: str) -> str:
    term = " ".join(term.split())
    return f'"{term}"' if " " in term else term


def _search(term: str, sort: str, pages: int, since: float) -> list[dict]:
    posts, after = [], None
    for _ in range(pages):
        params = {"q": _query(term), "sort": sort, "t": "week", "limit": 100, "type": "link"}
        if after:
            params["after"] = after
        data = _get("/search", params)
        listing = data.get("data", {}) if isinstance(data, dict) else {}
        children = [c["data"] for c in listing.get("children", []) if c.get("kind") == "t3"]
        posts.extend(children)
        after = listing.get("after")
        if not after or not children or min(p.get("created_utc", 0) for p in children) < since:
            break
    return posts


def _walk_comments(children: list, depth: int, out: list) -> None:
    for c in children:
        if c.get("kind") != "t1":
            continue  # "more" stubs
        d = c.get("data", {})
        body = (d.get("body") or "").strip()
        if body and body not in ("[deleted]", "[removed]") and d.get("author") != "AutoModerator":
            out.append({"id": d["id"], "body": body, "score": d.get("score"),
                        "created_utc": d.get("created_utc"), "depth": depth})
        replies = d.get("replies")
        if isinstance(replies, dict) and depth < 2:
            _walk_comments(replies.get("data", {}).get("children", []), depth + 1, out)


def _comments(post_id: str) -> list[dict]:
    data = _get(f"/comments/{post_id}", {"limit": COMMENT_LIMIT, "sort": "top", "depth": 3})
    if not isinstance(data, list) or len(data) < 2:
        return []
    out: list[dict] = []
    _walk_comments(data[1].get("data", {}).get("children", []), 0, out)
    return out[:COMMENT_LIMIT]


def collect(con: sqlite3.Connection, term: str, run_id: int, seen_at: str) -> dict:
    """Search the past week of posts for `term`, store them and the top posts' comments."""
    con.executescript(SCHEMA)
    t0 = time.monotonic()
    mode = _mode()
    since = time.time() - 7 * 86400
    try:
        new = _search(term, "new", NEW_PAGES, since)
        top = _search(term, "top", 1, since)
    except Unavailable as exc:
        hint = "" if mode == "oauth" else (
            "; anonymous access refused - set REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET for app-only OAuth")
        return {"status": "unavailable", "mode": mode, "reason": f"{exc}{hint}"}

    found: dict[str, dict] = {}
    for sort, lst in (("new", new), ("top", top)):
        for i, p in enumerate(lst):
            if p.get("created_utc", 0) < since:
                continue
            entry = found.setdefault(p["id"], {"post": p, "sorts": [], "position": i})
            entry["post"] = p
            if sort not in entry["sorts"]:
                entry["sorts"].append(sort)
            entry["position"] = min(entry["position"], i)

    for pid, e in found.items():
        p = e["post"]
        permalink = WWW + p.get("permalink", f"/comments/{pid}/")
        con.execute(
            "INSERT INTO rd_posts (id, subreddit, title, selftext, score, num_comments, upvote_ratio, created_utc,"
            " permalink, url, over_18, first_seen, last_seen, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (id) DO UPDATE SET score = excluded.score, num_comments = excluded.num_comments,"
            " upvote_ratio = excluded.upvote_ratio, title = excluded.title, selftext = excluded.selftext,"
            " last_seen = excluded.last_seen, run_id = excluded.run_id",
            (pid, p.get("subreddit", ""), p.get("title", ""), (p.get("selftext") or "")[:SNIPPET] or None,
             p.get("score"), p.get("num_comments"), p.get("upvote_ratio"), int(p.get("created_utc", 0)),
             permalink, p.get("url"), int(bool(p.get("over_18"))), seen_at, seen_at, run_id),
        )
        con.execute(
            "INSERT OR REPLACE INTO rd_post_terms (term, post_id, run_id, sorts, position, seen_at) VALUES (?,?,?,?,?,?)",
            (term, pid, run_id, ",".join(e["sorts"]), e["position"], seen_at),
        )
        con.execute(
            "INSERT OR REPLACE INTO rd_post_stats (post_id, run_id, seen_at, score, num_comments) VALUES (?,?,?,?,?)",
            (pid, run_id, seen_at, p.get("score"), p.get("num_comments")),
        )
    con.commit()

    n_comments, partial = 0, None
    ranked = sorted(found.values(), key=lambda e: e["post"].get("score") or 0, reverse=True)
    for e in ranked[:COMMENT_POSTS]:
        if not e["post"].get("num_comments"):
            continue
        try:
            comments = _comments(e["post"]["id"])
        except Unavailable as exc:
            partial = str(exc)
            break
        for c in comments:
            con.execute(
                "INSERT INTO rd_comments (id, post_id, body, score, created_utc, depth, first_seen, last_seen, run_id)"
                " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO UPDATE SET body = excluded.body,"
                " score = excluded.score, last_seen = excluded.last_seen, run_id = excluded.run_id",
                (c["id"], e["post"]["id"], c["body"], c["score"],
                 int(c["created_utc"]) if c["created_utc"] else None, c["depth"], seen_at, seen_at, run_id),
            )
        n_comments += len(comments)
        con.commit()

    per_day = Counter(
        datetime.fromtimestamp(e["post"]["created_utc"], timezone.utc).date().isoformat() for e in found.values()
    )
    subs = Counter(e["post"].get("subreddit", "") for e in found.values()).most_common()
    con.execute(
        "INSERT OR REPLACE INTO rd_term_stats (run_id, term, seen_at, mode, n_posts, posts_per_day, subreddits,"
        " n_comments) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, term, seen_at, mode, len(found), json.dumps(dict(sorted(per_day.items()))),
         json.dumps(subs), n_comments),
    )
    con.commit()
    out = {"status": "ok", "mode": mode, "posts": len(found), "comments": n_comments,
           "subreddits": len(subs), "seconds": round(time.monotonic() - t0, 1)}
    if partial:
        out["comments_stopped"] = partial
    return out


# ---------------------------------------------------------------- report
STOP = set("""
a about above after again against all also am an and any are aren't as at be because been before being below
between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each
even ever every few for from further get gets got had hadn't has hasn't have haven't having he he'd he'll he's
her here here's hers herself him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its
itself just let's like me more most much must mustn't my myself no nor not now of off on once one only or other
ought our ours ourselves out over own really same shan't she she'd she'll she's should shouldn't so some such
than that that's the their theirs them themselves then there there's these they they'd they'll they're they've
this those through to too under until up us very was wasn't we we'd we'll we're we've were weren't what what's
when when's where where's which while who who's whom why why's will with won't would wouldn't you you'd you'll
you're you've your yours yourself yourselves im ive dont didnt doesnt cant thats youre isnt its yeah yes oh lol
ok okay gt amp www http https com reddit deleted removed edit thing things think know going go people make made
see way want say said lot pretty actually still back well also
""".split())
# Kept in bigrams even though they are stopwords: they carry the flavour judgement.
FLAVOUR_KEEP = {"too", "like", "not", "very", "more", "less", "much", "so"}
WORD_RE = re.compile(r"[a-z][a-z']+")
URL_RE = re.compile(r"https?://\S+|\[[^\]]*\]\([^)]*\)")
TASTES_RE = re.compile(r"\b(?:tastes?|tasted|tasting|smells?|flavou?r(?:ed)?) like ([a-z][a-z' -]{2,40}?)(?=[.,!?;:\n)]|$| and | but )",
                       re.I)


def _tokens(text: str) -> list[str]:
    return [w.strip("'") for w in WORD_RE.findall(URL_RE.sub(" ", text.lower()))]


def comment_phrases(bodies: list[str], term: str, n: int = 12) -> tuple[list, list, list]:
    """(bigrams, words, 'tastes like ...' completions), each counted once per comment."""
    term_words = set(_tokens(term))
    bigrams, words, likes = Counter(), Counter(), Counter()
    for body in bodies:
        toks = _tokens(body)
        seen_b = set()
        for a, b in zip(toks, toks[1:]):
            if {a, b} <= term_words:
                continue
            content = [w for w in (a, b) if w not in STOP]
            if not content or any(w in STOP and w not in FLAVOUR_KEEP for w in (a, b)):
                continue
            seen_b.add(f"{a} {b}")
        bigrams.update(seen_b)
        words.update({w for w in toks if w not in STOP and w not in term_words and len(w) > 2})
        likes.update({m.group(1).strip().lower() for m in TASTES_RE.finditer(body)})
    return bigrams.most_common(n), words.most_common(n), likes.most_common(n)


def report(con: sqlite3.Connection, term: str) -> list[str]:
    """Posts/day, top subreddits, top 3 posts, frequent comment phrases for the latest run."""
    try:
        st = con.execute(
            "SELECT run_id, n_posts, posts_per_day, subreddits, n_comments, mode FROM rd_term_stats"
            " WHERE term = ? ORDER BY run_id DESC LIMIT 2",
            (term,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    if not st:
        return []
    run_id, n_posts, per_day_json, subs_json, n_comments, mode = st[0]
    per_day = json.loads(per_day_json or "{}")
    subs = json.loads(subs_json or "[]")
    prev = f" (previous run {st[1][1]})" if len(st) > 1 else ""
    lines = [f"reddit: {n_posts} posts in the past week{prev}, {n_posts / 7:.1f}/day, {n_comments} comments read [{mode}]"]
    if per_day:
        lines.append("reddit posts/day: " + "  ".join(f"{d[5:]} {n}" for d, n in sorted(per_day.items())[-8:]))
    if subs:
        lines.append("reddit top subreddits: " + ", ".join(f"r/{s} {n}" for s, n in subs[:8]))
    posts = con.execute(
        "SELECT p.id, p.subreddit, p.title, p.score, p.num_comments, p.permalink FROM rd_post_terms t"
        " JOIN rd_posts p ON p.id = t.post_id WHERE t.term = ? AND t.run_id = ? ORDER BY p.score DESC LIMIT 3",
        (term, run_id),
    ).fetchall()
    for p in posts:
        growth = con.execute(
            "SELECT score FROM rd_post_stats WHERE post_id = ? ORDER BY run_id LIMIT 1", (p[0],)
        ).fetchone()
        delta = f" (+{p[3] - growth[0]} since first seen)" if growth and growth[0] is not None and p[3] > growth[0] else ""
        lines.append(f"  {p[3]:>6} pts {p[4]:>4} cmt  r/{p[1]}: {p[2][:90]}{delta}  {p[5]}")
    bodies = [r[0] for r in con.execute(
        "SELECT c.body FROM rd_comments c WHERE c.post_id IN"
        " (SELECT post_id FROM rd_post_terms WHERE term = ? AND run_id = ?)",
        (term, run_id),
    )]
    if bodies:
        bigrams, words, likes = comment_phrases(bodies, term)
        if bigrams:
            text = ", ".join(f"{b} ({n})" for b, n in bigrams if n > 1) or ", ".join(b for b, _ in bigrams[:8])
            lines.append("reddit comment phrases: " + text)
        if words:
            lines.append("reddit comment words: " + ", ".join(f"{w} ({n})" for w, n in words))
        if likes:
            lines.append("reddit 'tastes like': " + "; ".join(f"{w} ({n})" if n > 1 else w for w, n in likes[:8]))
    return lines


def main() -> int:
    import argparse

    p = argparse.ArgumentParser(description="Reddit smoke test against a scratch DB")
    p.add_argument("--db", required=True)
    p.add_argument("--run-id", type=int, default=1)
    p.add_argument("terms", nargs="+")
    a = p.parse_args()
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for term in a.terms:
        print(f"[{term}]", file=sys.stderr, flush=True)
        out = collect(con, term, a.run_id, now_iso())
        print(json.dumps(out))
        for line in report(con, term):
            print("  " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
