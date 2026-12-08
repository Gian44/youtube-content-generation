import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pull  # noqa: E402


def vid(i, views, privacy="public", published="2026-12-01T01:00:00Z", seconds=40, publish_at=""):
    return {"id": i, "title": "t" + i, "published": published, "publish_at": publish_at, "privacy": privacy,
            "seconds": seconds, "kind": "short" if seconds <= 180 else "long", "views": views, "likes": 1, "comments": 0}


CH = {"title": "X", "subscribers": 9, "views": 100, "videos": 2}


def test_iso_seconds():
    assert pull.iso_seconds("PT1H2M3S") == 3723
    assert pull.iso_seconds("PT45S") == 45
    assert pull.iso_seconds("P1DT1S") == 86401
    assert pull.iso_seconds("") == 0 and pull.iso_seconds("junk") == 0


def test_credentials_never_borrow_a_token():
    env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "sleep"}
    assert pull.credentials(env, "") == ("a", "b", "sleep")
    assert pull.credentials(env, "_CINYBE") is None
    env.update(YT_REFRESH_TOKEN_CINYBE="c", YT_CLIENT_ID_CINYBE="own")
    assert pull.credentials(env, "_CINYBE") == ("own", "b", "c")


def test_merge_adds_a_row_a_day_and_is_idempotent():
    d1 = pull.merge(None, "s", "UC1", CH, [vid("a", 5)], "2026-12-01")
    assert d1["videos"]["a"]["days"] == [["2026-12-01", 5, 1, 0]]
    assert d1["videos"]["a"]["public_since"] == "2026-12-01"
    again = pull.merge(d1, "s", "UC1", CH, [vid("a", 7)], "2026-12-01")
    assert again["videos"]["a"]["days"] == [["2026-12-01", 7, 1, 0]] and len(again["days"]) == 1
    d2 = pull.merge(again, "s", "UC1", CH, [vid("a", 9)], "2026-12-02")
    assert [r[1] for r in d2["videos"]["a"]["days"]] == [7, 9]
    assert [r[0] for r in d2["days"]] == ["2026-12-01", "2026-12-02"]


def test_merge_stops_daily_rows_after_30_days_but_keeps_last():
    old = pull.merge(None, "s", "UC1", CH, [vid("a", 5)], "2026-12-01")
    late = pull.merge(old, "s", "UC1", CH, [vid("a", 50)], "2027-01-05")
    assert len(late["videos"]["a"]["days"]) == 1
    assert late["videos"]["a"]["last"] == ["2027-01-05", 50, 1, 0]


def test_scheduled_video_gets_rows_only_once_public_and_from_its_publish_time():
    s = vid("a", 0, privacy="private", published="2026-12-01T01:00:00Z", publish_at="2026-12-03T02:30:00Z")
    d1 = pull.merge(None, "s", "UC1", CH, [s], "2026-12-01")
    assert d1["videos"]["a"]["days"] == [] and "public_since" not in d1["videos"]["a"]
    d3 = pull.merge(d1, "s", "UC1", CH, [vid("a", 4)], "2026-12-03")
    assert d3["videos"]["a"]["public_since"] == "2026-12-03"
    assert d3["videos"]["a"]["days"] == [["2026-12-03", 4, 1, 0]]


def test_private_video_gets_no_daily_row_and_a_missing_one_keeps_its_history():
    d1 = pull.merge(None, "s", "UC1", CH, [vid("a", 5), vid("b", 3)], "2026-12-01")
    d2 = pull.merge(d1, "s", "UC1", CH, [vid("a", 6, privacy="private")], "2026-12-02")
    assert len(d2["videos"]["a"]["days"]) == 1 and d2["videos"]["a"]["privacy"] == "private"
    assert d2["videos"]["b"]["gone_since"] == "2026-12-02" and d2["videos"]["b"]["days"]
    d3 = pull.merge(d2, "s", "UC1", CH, [vid("a", 6, privacy="private")], "2026-12-03")
    assert d3["videos"]["b"]["gone_since"] == "2026-12-02"


class _Call:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeYT:
    """channels / playlistItems / videos with two pages of uploads."""

    def __init__(self, channel_id="UC1"):
        self.channel_id = channel_id
        self.video_calls = []

    def channels(self):
        return self

    def playlistItems(self):
        return self._Items(self)

    def videos(self):
        return self._Videos(self)

    def list(self, **kw):
        return _Call({"items": [{"id": self.channel_id, "snippet": {"title": "X"},
                                 "statistics": {"subscriberCount": "9", "viewCount": "100", "videoCount": "3"},
                                 "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})

    class _Items:
        def __init__(self, outer):
            self.outer = outer

        def list(self, pageToken=None, **kw):
            if pageToken is None:
                return _Call({"items": [{"contentDetails": {"videoId": "a"}}, {"contentDetails": {"videoId": "b"}}],
                              "nextPageToken": "p2"})
            return _Call({"items": [{"contentDetails": {"videoId": "c"}}]})

    class _Videos:
        def __init__(self, outer):
            self.outer = outer

        def list(self, id="", **kw):
            self.outer.video_calls.append(id)
            return _Call({"items": [{"id": i, "snippet": {"title": i, "publishedAt": "2026-12-01T00:00:00Z"},
                                     "statistics": {"viewCount": "4", "likeCount": "1"},
                                     "status": {"privacyStatus": "public"},
                                     "contentDetails": {"duration": "PT8M3S" if i == "c" else "PT40S"}}
                                    for i in id.split(",")]})


def test_fetch_pages_and_kinds():
    yt = FakeYT()
    channel, videos = pull.fetch(yt, "UC1")
    assert channel == {"title": "X", "subscribers": 9, "views": 100, "videos": 3}
    assert yt.video_calls == ["a,b,c"]
    assert [(v["id"], v["kind"], v["views"], v["comments"]) for v in videos] == [
        ("a", "short", 4, None), ("b", "short", 4, None), ("c", "long", 4, None)]


def test_fetch_refuses_another_channels_token():
    try:
        pull.fetch(FakeYT("UCother"), "UC1")
    except RuntimeError as exc:
        assert "expected UC1" in str(exc)
    else:
        raise AssertionError("no error")


def test_run_writes_what_it_can_and_counts_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(pull, "CHANNELS", [("one", "UC1", ""), ("two", "UC2", "_TWO"), ("three", "UC3", "_THREE")])
    env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "t", "YT_REFRESH_TOKEN_TWO": "t2"}
    failed = pull.run(env, str(tmp_path), "2026-12-01", client=lambda *a: FakeYT("UC1"))
    assert failed == 2                      # two: wrong channel; three: no token
    data = json.loads((tmp_path / "one.json").read_text())
    assert data["days"] == [["2026-12-01", 9, 100, 3]] and set(data["videos"]) == {"a", "b", "c"}
    assert not (tmp_path / "two.json").exists()
    assert "t2" not in (tmp_path / "one.json").read_text()


def test_dumps_is_json_with_one_video_per_line():
    d = pull.merge(None, "s", "UC1", CH, [vid("a", 5), vid("b", 3)], "2026-12-01")
    text = pull.dumps(d)
    assert json.loads(text) == d
    assert sum(1 for line in text.splitlines() if line.startswith('"a":') or line.startswith('"b":')) == 2
    assert json.loads(pull.dumps(pull.merge(None, "s", "UC1", CH, [], "2026-12-01")))["videos"] == {}


def test_a_video_left_out_of_the_uploads_list_is_asked_for_by_id_and_not_marked_gone(tmp_path, monkeypatch):
    # 2026-12-07: five public videos on three channels dropped out of playlistItems and were marked gone
    yt = FakeYT()
    _, videos = pull.fetch(yt, "UC1", known=["b", "old"])
    assert yt.video_calls == ["a,b,c,old"] and [v["id"] for v in videos] == ["a", "b", "c", "old"]
    monkeypatch.setattr(pull, "CHANNELS", [("one", "UC1", "")])
    env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "t"}
    first = pull.merge(None, "one", "UC1", CH, [vid("old", 5)], "2026-12-01")
    first["videos"]["old"]["gone_since"] = "2026-12-01"
    (tmp_path / "one.json").write_text(pull.dumps(first))
    assert pull.run(env, str(tmp_path), "2026-12-02", client=lambda *a: FakeYT("UC1")) == 0
    data = json.loads((tmp_path / "one.json").read_text())
    assert "gone_since" not in data["videos"]["old"] and data["videos"]["old"]["last"][0] == "2026-12-02"
