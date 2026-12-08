"""Daily public numbers for the four channels, committed as ``metrics/<channel>.json`` at the repo root.

Why: the manager runs start with no memory and could only read lifetime view counts on the day they ran,
so nobody could see when a video stopped being shown (2026-12-01 review: Shorts get one to four days of
views and then stop, on three channels). One row per video per day for its first 30 days answers that.

What it reads: each channel's own upload token (the same secrets the pipelines use), YouTube Data API
``channels``, ``playlistItems`` and ``videos`` — views, likes, comments, privacy, length. About 10 quota
units a channel. Retention, click-through and traffic sources are NOT here: they need the
``yt-analytics.readonly`` scope, which the tokens do not have yet (Gian re-approves each account once).

Nothing is uploaded or changed on YouTube. A channel whose token answers for another channel is skipped.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import sys

log = logging.getLogger("metrics")
TOKEN_URI = "https://oauth2.googleapis.com/token"
DAILY_DAYS = 30          # a video gets one row a day for this long after it went public, then only "last"
SHORT_MAX_SECONDS = 180  # YouTube's Shorts limit since 2024-10; length is the only signal the Data API gives

# slug, channel id, env suffix ("" = the shared names the Sleep On Facts pipeline uses)
CHANNELS = [
    ("sleep-on-facts", "UCL0c4HJpimIoLwd2GXEtdGQ", ""),
    ("cinybe-shorts", "UCEehxynqhRkeq3tF3qxTZkw", "_CINYBE"),
    ("block-quest", "UC6Mi2VBE1Of7l7xN1vHHhpg", "_BLOCKQUEST"),
    ("doodle-why", "UCFZmrxksWQhbgGVhijABCGQ", "_SYLUSNIX"),
]


def credentials(env: dict, suffix: str) -> tuple[str, str, str] | None:
    """(client id, client secret, refresh token) for a channel; the channel's own client wins over the
    shared one (same rule as ``bqd/config.py``), the refresh token is never borrowed from another channel."""
    token = env.get(f"YT_REFRESH_TOKEN{suffix}") or ""
    cid = env.get(f"YT_CLIENT_ID{suffix}") or env.get("YT_CLIENT_ID") or ""
    secret = env.get(f"YT_CLIENT_SECRET{suffix}") or env.get("YT_CLIENT_SECRET") or ""
    return (cid, secret, token) if (cid and secret and token) else None


def build_client(cid: str, secret: str, token: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(None, refresh_token=token, token_uri=TOKEN_URI, client_id=cid, client_secret=secret)
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def iso_seconds(value: str) -> int:
    """'PT1H2M3S' → 3723; anything unreadable → 0."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def fetch(yt, expected_id: str, known=()) -> tuple[dict, list[dict]]:
    """(channel row, video rows) for the channel this token belongs to. Raises if it is not ``expected_id``.
    ``known``: ids already in the stored file. The uploads list sometimes leaves a video out for days while it is
    still public (five on three channels, 2026-12-07), so those are asked for by id as well; only a video the
    API no longer returns is treated as gone."""
    resp = yt.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise RuntimeError("token valid but no channel returned")
    ch = items[0]
    if ch.get("id") != expected_id:
        raise RuntimeError(f"token belongs to channel {ch.get('id')}, expected {expected_id}")
    stats = ch.get("statistics") or {}
    channel = {
        "title": (ch.get("snippet") or {}).get("title") or "",
        "subscribers": None if stats.get("hiddenSubscriberCount") else _int(stats.get("subscriberCount")),
        "views": _int(stats.get("viewCount")),
        "videos": _int(stats.get("videoCount")),
    }
    uploads = ((ch.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or ""
    ids: list[str] = []
    page = None
    while uploads:
        r = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50, pageToken=page).execute()
        ids += [(i.get("contentDetails") or {}).get("videoId") for i in r.get("items") or []]
        page = r.get("nextPageToken")
        if not page:
            break
    ids = [i for i in dict.fromkeys(ids) if i]
    listed = len(ids)
    ids += [i for i in dict.fromkeys(known) if i and i not in set(ids)]
    videos: list[dict] = []
    for start in range(0, len(ids), 50):
        r = yt.videos().list(part="snippet,statistics,status,contentDetails", id=",".join(ids[start:start + 50]),
                             maxResults=50).execute()
        for v in r.get("items") or []:
            sn, st, status = v.get("snippet") or {}, v.get("statistics") or {}, v.get("status") or {}
            if sn.get("channelId") not in (None, "", expected_id):        # a known id that is not this channel's
                continue
            seconds = iso_seconds((v.get("contentDetails") or {}).get("duration") or "")
            videos.append({
                "id": v.get("id"),
                "title": sn.get("title") or "",
                "published": sn.get("publishedAt") or "",        # upload time for a scheduled video
                "publish_at": status.get("publishAt") or "",     # set while it is still scheduled
                "privacy": status.get("privacyStatus") or "",
                "seconds": seconds,
                "kind": "short" if 0 < seconds <= SHORT_MAX_SECONDS else "long",
                "views": _int(st.get("viewCount")), "likes": _int(st.get("likeCount")),
                "comments": _int(st.get("commentCount")),
            })
    back = [v["id"] for v in videos if v["id"] in set(ids[listed:])]
    if back:
        log.info("%d video(s) missing from the uploads list but still there: %s", len(back), ", ".join(back))
    return channel, videos


def _date(stamp: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat((stamp or "")[:10])
    except ValueError:
        return None


def merge(old: dict | None, slug: str, channel_id: str, channel: dict, videos: list[dict], today: str) -> dict:
    """Fold today's reading into the stored file. Pure: same inputs, same output; a second run on the same
    day replaces that day's rows instead of adding to them."""
    out = {"channel": slug, "channel_id": channel_id, "title": channel.get("title") or (old or {}).get("title", ""),
           "updated": today,
           "note": "days rows are [date, views, likes, comments]; channel rows are [date, subscribers, views, videos]. "
                   f"A video has a row a day for {DAILY_DAYS} days after it went public; 'last' is always the newest "
                   "reading. A video missing from a reading keeps its rows and gets gone_since.",
           "days": [r for r in (old or {}).get("days", []) if r and r[0] != today],
           "videos": {}}
    out["days"].append([today, channel.get("subscribers"), channel.get("views"), channel.get("videos")])
    now = dt.date.fromisoformat(today)
    before = (old or {}).get("videos", {})
    seen = set()
    for v in videos:
        vid = v["id"]
        seen.add(vid)
        prev = before.get(vid, {})
        row = {k: v[k] for k in ("title", "published", "privacy", "seconds", "kind")}
        if v.get("publish_at"):
            row["publish_at"] = v["publish_at"]
        # the day it went public: the scheduled time once it has passed, else the upload day; kept once known
        public_since = prev.get("public_since") or ""
        if not public_since and v["privacy"] == "public":
            public_since = (prev.get("publish_at") or v["published"])[:10] or today
        if public_since:
            row["public_since"] = public_since
        days = [r for r in prev.get("days", []) if r and r[0] != today]
        start = _date(public_since)
        if v["privacy"] == "public" and start and (now - start).days <= DAILY_DAYS:
            days.append([today, v["views"], v["likes"], v["comments"]])
        row["days"] = days
        row["last"] = [today, v["views"], v["likes"], v["comments"]]
        out["videos"][vid] = row
    for vid, prev in before.items():          # deleted, or dropped from the uploads list: keep the history
        if vid not in seen:
            gone = dict(prev)
            gone.setdefault("gone_since", today)
            out["videos"][vid] = gone
    return out


def dumps(data: dict) -> str:
    """One video per line, so a day's commit is a readable diff and a merge conflict stays on one line."""
    def one(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    head = [f"{one(k)}:{one(v)}" for k, v in data.items() if k != "videos"]
    vids = [f"{one(k)}:{one(v)}" for k, v in data.get("videos", {}).items()]
    return "{\n" + ",\n".join(head) + ',\n"videos":{\n' + ",\n".join(vids) + "\n}}\n"


def run(env: dict, out_dir: str, today: str, client=build_client) -> int:
    """Pull every channel that has credentials; returns how many failed (the others are still written)."""
    os.makedirs(out_dir, exist_ok=True)
    failed = 0
    for slug, channel_id, suffix in CHANNELS:
        cred = credentials(env, suffix)
        if not cred:
            log.warning("%s: no credentials in the environment, skipped", slug)
            failed += 1
            continue
        path = os.path.join(out_dir, f"{slug}.json")
        known: list[str] = []
        try:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    known = list((json.load(f).get("videos") or {}))
        except (OSError, ValueError):
            known = []
        try:
            channel, videos = fetch(client(*cred), channel_id, known)
        except Exception as exc:  # one dead token must not cost the other three channels their day
            log.error("%s: %s: %s", slug, type(exc).__name__, str(exc)[:300])
            failed += 1
            continue
        old = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
        data = merge(old, slug, channel_id, channel, videos, today)
        with open(path, "w", encoding="utf-8") as f:
            f.write(dumps(data))
        public = sum(1 for v in videos if v["privacy"] == "public")
        log.info("%s: %d videos (%d public), subscribers %s, channel views %s", slug, len(videos), public,
                 channel.get("subscribers"), channel.get("views"))
    return failed


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    failed = run(dict(os.environ), os.path.join(root, "metrics"), today)
    if failed == len(CHANNELS):
        log.error("no channel could be read")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
