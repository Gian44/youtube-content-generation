import json
import shutil
import subprocess
from pathlib import Path

import pytest

from sof import shorts
from sof.config import Config

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


class FakeLLM:
    def __init__(self, data):
        self.data, self.calls = data, []

    def generate_json(self, prompt, **kw):
        self.calls.append((prompt, kw))
        return self.data


SECTIONS = [{"heading": "The Lagoon", "body": "The city sits on 118 islands. " * 20},
            {"heading": "Wooden Foundations", "body": "Millions of alder logs hold the city up. " * 20}]


def test_write_short_cleans_and_appends_cta():
    llm = FakeLLM({"section": 1, "hook_title": "Venice Stands on Millions of Logs",
                   "narration": "Venice rests on wooden posts! There are millions of them. They were driven "
                                "into the mud centuries ago. Without oxygen the wood hardened like stone. "
                                "That is why the city still stands today. And here is a sentence that will be cut"})
    out = shorts.write_short(llm, topic="Venice", sections=SECTIONS, words=40, model="fast")
    assert out["section"] == 1 and out["hook_title"] == "Venice Stands on Millions of Logs"
    assert "!" not in out["narration"].replace(shorts.CTA_LINE, "")
    assert out["narration"].endswith(shorts.CTA_LINE)
    assert "will be cut" not in out["narration"]           # trimmed on a sentence boundary at the word cap
    assert "Venice" in llm.calls[0][0] and "1: Wooden Foundations" in llm.calls[0][0]
    assert llm.calls[0][1]["model"] == "fast"


def test_write_short_rejects_thin_output_and_bad_section():
    with pytest.raises(RuntimeError):
        shorts.write_short(FakeLLM({"narration": "Too short.", "section": 0}), topic="X", sections=SECTIONS, words=100, model="m")
    out = shorts.write_short(FakeLLM({"narration": "One. " * 30, "section": "nine", "hook_title": "Shocking Secret Of X"}),
                             topic="Venice", sections=SECTIONS, words=100, model="m")
    assert out["section"] == 0                                   # unparsable → first chapter
    assert out["hook_title"] == "One Strange Fact About Venice"  # clickbait words → safe fallback


def test_caption_cues_cover_the_audio_in_order():
    text = "Venice rests on wooden posts. There are millions of them, driven into the mud, centuries ago, one by one. Done."
    cues = shorts.caption_cues(text, 10.0, max_chars=40)
    assert cues[0][0] == 0 and abs(cues[-1][1] - 10.0) < 0.01
    assert all(a[1] == b[0] for a, b in zip(cues, cues[1:]))
    assert all(len(c[2]) <= 40 or "," not in c[2] for c in cues)
    assert len(cues) >= 4


def test_choose_photos_prefers_named_things_from_the_fact_chapter(tmp_path):
    files = {}
    for n in ("a", "b", "c", "d"):
        f = tmp_path / f"{n}.jpg"; f.write_bytes(b"x"); files[n] = str(f)
    plan = [{"section": 0, "entity": None, "image": files["a"]},
            {"section": 1, "entity": "logs", "image": files["b"]},
            {"section": 1, "entity": None, "image": files["c"]},
            {"section": 1, "entity": "logs", "image": "/nope/missing.jpg"}]
    reel = [files["d"], files["a"]]
    out = shorts.choose_photos(section=1, plan=plan, reel=reel, labels={files["d"]: "subject"}, want=3)
    assert out == [files["b"], files["c"], files["d"]]
    assert shorts.choose_photos(section=5, plan=None, reel=reel, labels={}, want=9) == [files["d"], files["a"]]


def test_short_metadata():
    assert shorts.short_title("Venice Stands on Millions of Logs", "Venice") == "Venice Stands on Millions of Logs #Shorts"
    assert len(shorts.short_title("x" * 120, "Venice")) <= 100
    d = shorts.short_description(long_video_id="kdYKy-Fz3Ts", topic="Venice", category="cities, islands & landscapes",
                                 hours=3, credit_lines=["Ann · CC BY-SA 4.0 · Wikimedia Commons"])
    assert d.splitlines()[1] == "https://youtu.be/kdYKy-Fz3Ts" and "#Shorts" in d and "geography" in d
    assert "github" not in d.lower() and "AI" not in d
    tags = shorts.short_tags("Venice", "cities")
    assert "shorts" in tags and "venice" in tags
    assert shorts.short_publish_at("2026-10-13T00:30:00Z", delay_minutes=60) == "2026-10-13T01:30:00Z"
    assert shorts.short_publish_at(None, delay_minutes=60) is None
    # one Short a day after the first
    assert shorts.short_publish_at("2026-10-13T00:30:00Z", delay_minutes=60, index=1) == "2026-10-14T01:30:00Z"
    assert shorts.short_publish_at("2026-10-13T00:30:00Z", delay_minutes=60, index=2, spacing_hours=24) == "2026-10-15T01:30:00Z"
    # long video published at once (manual rerun): first Short at once, the rest a day apart from now
    from datetime import datetime, timezone
    now = datetime(2026, 10, 19, 9, 41, 27, tzinfo=timezone.utc)
    assert shorts.short_publish_at(None, delay_minutes=60, index=0, now=now) is None
    assert shorts.short_publish_at(None, delay_minutes=60, index=2, now=now) == "2026-10-21T09:41:00Z"


def test_config_and_cli_flags():
    from sof.config import parse_args
    cfg = Config()
    assert cfg.shorts_enabled and cfg.shorts_height == 1920 and cfg.shorts_delay_minutes == 60
    assert cfg.shorts_count == 3 and cfg.shorts_spacing_hours == 8
    assert parse_args(["--no-shorts"]).no_shorts and not parse_args([]).no_shorts


def _frame(path, t, w, h):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(int)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_build_video_fills_the_frame_with_panned_photos_and_a_clip_and_no_credit_block(tmp_path):
    """Felix 2026-11: every frame filled (no small photo on a blurred letterbox), footage mixed in, no credits on the
    frame; only the emphasis words."""
    import numpy as np
    from PIL import Image
    colours = [(200, 60, 60), (60, 160, 60), (60, 60, 200)]
    media = []
    for i, size in enumerate(((1600, 900), (800, 1400), (1200, 1200))):
        p = tmp_path / f"p{i}.jpg"; Image.new("RGB", size, colours[i]).save(p); media.append(str(p))
    clips = tmp_path / "footage"; clips.mkdir()
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=854x480:r=25:d=6", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(clips / "c.mp4")], check=True)
    (clips / "footage.json").write_text(json.dumps([{"file": "c.mp4", "skip": 0.0, "seconds": 6.0, "slow": 1.5}]))
    media.insert(1, str(clips / "c.mp4"))
    audio = tmp_path / "short.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=8", "-ac", "1", str(audio)], check=True)
    narration = "Venice rests on 10 million wooden posts. Millions of them. " + shorts.CTA_LINE
    out = shorts.build_video(photos=media, narration=narration, audio=str(audio), work=tmp_path, title="Venice Stands on Logs",
                             brand="Sleep On Facts", width=270, height=480, fps=24)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,duration",
                            "-of", "json", out], capture_output=True, text=True, check=True)
    st = json.loads(probe.stdout)["streams"][0]
    assert (st["width"], st["height"]) == (270, 480) and abs(float(st["duration"]) - 8.0) < 0.3
    assert not (tmp_path / "short_tmp" / "credit.png").exists() and (tmp_path / "short_tmp" / "word_000.png").exists()
    assert not list((tmp_path / "short_tmp").glob("cue_*.png"))          # no full captions (Felix 2026-11)
    per = (8.0 + 0.5 * 3) / 4
    for k, col in ((0, colours[0]), (2, colours[1]), (3, colours[2])):   # each photo covers the whole frame
        f = _frame(out, per * k + per / 2 - 0.25 * k, 270, 480)
        for band in (f[10:60], f[200:280], f[420:470]):                 # top, middle and bottom: the photo itself
            assert np.abs(band.reshape(-1, 3).mean(axis=0) - col).max() < 30, (k, band.reshape(-1, 3).mean(axis=0))
    a, b = _frame(out, per + 0.6, 270, 480), _frame(out, per + 1.4, 270, 480)
    assert np.abs(a - b).mean() > 3                                      # the clip slot moves


def test_make_is_resumable_and_uses_cached_files(tmp_path, monkeypatch):
    cfg = Config(openai_api_key="k", tts_backend="openai")
    (tmp_path / "short.json").write_text(json.dumps({"section": 0, "hook_title": "H", "narration": "A fact. " + shorts.CTA_LINE}))
    (tmp_path / "short.mp3").write_bytes(b"a")
    (tmp_path / "short.mp4").write_bytes(b"v")
    p = tmp_path / "x.jpg"; p.write_bytes(b"j")
    monkeypatch.setattr(shorts.tts, "duration_seconds", lambda path: 48.0)
    monkeypatch.setattr(shorts.tts, "synthesize", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no TTS when cached")))
    meta = shorts.make(cfg, llm=None, work=tmp_path, topic="T", sections=SECTIONS, plan=None, reel=[str(p)], labels={})
    assert meta["path"].endswith("short.mp4") and meta["seconds"] == 48.0 and meta["photos"] == [str(p)]


def test_upload_short_schedules_after_the_long_video():
    from sof import upload
    seen = {}
    class YT: pass
    def fake_upload(yt, path, body, thumb, **kw):
        seen.update(body=body, path=path, thumb=thumb); return "SHORT1"
    orig = upload.upload_video
    upload.upload_video = fake_upload
    try:
        cfg = Config(privacy="public", shorts_delay_minutes=60)
        vid, title, at = shorts.upload_short(YT(), cfg, meta={"hook_title": "Venice Stands on Logs", "path": "/w/short.mp4"},
                                         long_video_id="LONG1", long_publish_at="2026-10-13T00:30:00Z", topic="Venice",
                                         category="cities", hours=3,
                                         credit_rows=[{"source": "commons", "license": "CC BY-SA 4.0", "artist": "Ann"}])
    finally:
        upload.upload_video = orig
    assert vid == "SHORT1" and title.endswith("#Shorts") and seen["thumb"] is None
    st = seen["body"]["status"]
    assert st["privacyStatus"] == "private" and st["publishAt"] == "2026-10-13T01:30:00Z" == at
    assert "https://youtu.be/LONG1" in seen["body"]["snippet"]["description"] and "Ann" in seen["body"]["snippet"]["description"]


def test_short_description_links_the_credits_page_instead_of_naming_authors():
    d = shorts.short_description(long_video_id="L", topic="Venice", category="cities", hours=3,
                                 credit_lines=["Ann · CC BY-SA 4.0 · Wikimedia Commons"], credits_url="https://c.workers.dev/2026-11-07-venice")
    assert "Photo and footage credits (authors and licences): https://c.workers.dev/2026-11-07-venice" in d and "Ann" not in d
    assert d.rstrip().endswith("#sleep #geography #Venice") or "#Shorts" in d


def test_title_band_keeps_every_word(tmp_path):
    from PIL import Image, ImageDraw
    d = ImageDraw.Draw(Image.new("RGBA", (1080, 1920)))
    long = "Earliest Jet Propulsion Was a Wooden Bird, 400 BC"      # 2026-11-07: lost its "BC" to a 2-line cut
    lines, size = shorts.title_lines(d, long, width=1080, height=1920)
    assert " ".join(lines) == long.upper() and len(lines) <= 3 and size >= 46
    short, size2 = shorts.title_lines(d, "Venice Stands on 10 Million Logs", width=1080, height=1920)
    assert len(short) <= 2 and size2 == 58                          # two lines at full size, as before
    silly, _ = shorts.title_lines(d, "word " * 40, width=1080, height=1920)
    assert len(silly) == 3 and silly[-1].endswith(" …")
    out = shorts.title_png(long, "Sleep On Facts", str(tmp_path / "t.png"), width=1080, height=1920)
    box = Image.open(out).getchannel("A").getbbox()
    assert box and box[3] / 1920 <= 0.26                            # the band ends above the photo (28 % down)


THREE = [{"heading": "The Lagoon", "body": "The city sits on 118 islands. " * 20},
         {"heading": "Wooden Foundations", "body": "Millions of alder logs hold the city up. " * 20},
         {"heading": "Glass", "body": "Murano glassmakers were not allowed to leave. " * 20}]
LONG = "This sentence is here to give the narration enough words to pass the floor. " * 3


def test_write_shorts_returns_distinct_chapters_titles_and_closing_lines():
    llm = FakeLLM({"shorts": [
        {"section": 1, "hook_title": "Venice Stands on Millions of Logs", "narration": "Logs hold Venice up. " + LONG},
        {"section": 1, "hook_title": "Another Log Fact", "narration": "Same chapter again. " + LONG},      # dropped: same chapter
        {"section": 0, "hook_title": "Shocking Secret", "narration": "Venice has 118 islands. " + LONG},   # clickbait → fallback
        {"section": 2, "hook_title": "Murano Kept Its Glassmakers", "narration": "Too thin."},          # dropped: thin
        {"section": 2, "hook_title": "Murano Kept Its Glassmakers", "narration": "Glassmakers stayed. " + LONG},
        {"section": 0, "hook_title": "Extra", "narration": "Beyond the count. " + LONG}]})
    out = shorts.write_shorts(llm, topic="Venice", sections=THREE, words=60, model="fast", count=3)
    assert [o["section"] for o in out] == [1, 0, 2]
    assert out[1]["hook_title"] == "A Surprising Fact About Venice"            # second fallback title, not a repeat of the first
    assert [o["narration"].endswith(c) for o, c in zip(out, shorts.CTA_LINES)] == [True, True, True]
    assert "Write 3 different Shorts" in llm.calls[0][0] and llm.calls[0][1]["model"] == "fast"


def test_write_shorts_raises_when_nothing_usable_and_count_one_uses_single_prompt():
    with pytest.raises(RuntimeError):
        shorts.write_shorts(FakeLLM({"shorts": [{"section": 0, "narration": "Thin."}]}), topic="X", sections=THREE,
                            words=60, model="m", count=3)
    one = shorts.write_shorts(FakeLLM({"section": 2, "hook_title": "Murano Kept Its Glassmakers", "narration": LONG}),
                              topic="Venice", sections=THREE, words=60, model="m", count=1)
    assert len(one) == 1 and one[0]["section"] == 2 and one[0]["narration"].endswith(shorts.CTA_LINE)


def test_choose_photos_avoids_photos_of_earlier_shorts(tmp_path):
    files = []
    for n in "abc":
        f = tmp_path / f"{n}.jpg"; f.write_bytes(b"x"); files.append(str(f))
    out = shorts.choose_photos(section=0, plan=None, reel=files, labels={}, want=2, avoid={files[0]})
    assert out == [files[1], files[2]]
    assert shorts.choose_photos(section=0, plan=None, reel=files, labels={}, want=3, avoid=set(files[:2])) == [files[2], files[0], files[1]]


def test_make_all_writes_once_and_renders_each_short_under_its_own_name(tmp_path, monkeypatch):
    cfg = Config(openai_api_key="k", tts_backend="openai")
    llm = FakeLLM({"shorts": [{"section": i, "hook_title": f"Fact Number {w} About Venice", "narration": LONG}
                              for i, w in enumerate(("One", "Two", "Three"))]})
    photos = []
    for n in "abcdef":
        f = tmp_path / f"{n}.jpg"; f.write_bytes(b"x"); photos.append(str(f))
    built = []
    monkeypatch.setattr(shorts.tts, "synthesize", lambda texts, out_dir, **k: [str(Path(out_dir) / "p.mp3")])
    monkeypatch.setattr(shorts.render, "run", lambda cmd, t: Path(cmd[-1]).write_bytes(b"a"))
    monkeypatch.setattr(shorts.tts, "duration_seconds", lambda path: 47.0)
    def fake_build(*, photos, work, name, **k):
        built.append((name, list(photos))); p = work / f"{name}.mp4"; p.write_bytes(b"v"); return str(p)
    monkeypatch.setattr(shorts, "build_video", fake_build)
    cfg.shorts_photos = 2
    metas = shorts.make_all(cfg, llm=llm, work=tmp_path, topic="Venice", sections=THREE, plan=None, reel=photos,
                            labels={}, count=3)
    assert [m["index"] for m in metas] == [0, 1, 2] and [n for n, _ in built] == ["short", "short2", "short3"]
    assert [Path(m["path"]).name for m in metas] == ["short.mp4", "short2.mp4", "short3.mp4"]
    assert len({p for _, ps in built for p in ps}) == 6                   # no photo repeated across the three
    assert (tmp_path / "shorts.json").exists() and (tmp_path / "short3.json").exists()
    # rerun: nothing is written or rendered again
    llm.calls.clear(); built.clear()
    again = shorts.make_all(cfg, llm=llm, work=tmp_path, topic="Venice", sections=THREE, plan=None, reel=photos,
                            labels={}, count=3)
    assert llm.calls == [] and built == [] and [m["hook_title"] for m in again] == [m["hook_title"] for m in metas]


def test_make_all_skips_a_failing_short(tmp_path, monkeypatch):
    cfg = Config(openai_api_key="k", tts_backend="openai")
    (tmp_path / "shorts.json").write_text(json.dumps([{"section": i, "hook_title": f"T{i}", "narration": "N."} for i in range(3)]))
    def make(cfg, *, index, item, **kw):
        if index == 1:
            raise RuntimeError("tts down")
        return {**item, "index": index, "photos": [f"p{index}"], "path": f"s{index}.mp4", "seconds": 40.0}
    monkeypatch.setattr(shorts, "make", make)
    metas = shorts.make_all(cfg, llm=None, work=tmp_path, topic="V", sections=THREE, plan=None, reel=[], labels={},
                            count=3)
    assert [m["index"] for m in metas] == [0, 2]


def _clip_dir(tmp_path, names):
    d = tmp_path / "footage"; d.mkdir(exist_ok=True)
    rows = []
    for n in names:
        (d / n).write_bytes(b"v"); rows.append({"file": n, "skip": 0.0, "seconds": 12.0, "slow": 1.5})
    (d / "footage.json").write_text(json.dumps(rows))
    return [str(d / n) for n in names]


def test_choose_photos_mixes_in_the_chapters_clips_and_the_subjects_clips(tmp_path):
    files = {}
    for n in "abcdef":
        f = tmp_path / f"{n}.jpg"; f.write_bytes(b"x"); files[n] = str(f)
    thing_clip, placed_clip, own1, own2 = _clip_dir(tmp_path, ["t.mp4", "s.mp4", "o1.mp4", "o2.mp4"])
    stray = tmp_path / "cue.mp4"; stray.write_bytes(b"v")                       # an unchecked clip: never in a Short
    plan = [{"section": 1, "entity": "logs", "image": files["a"]}, {"section": 1, "entity": "logs", "image": thing_clip},
            {"section": 1, "entity": None, "image": placed_clip}, {"section": 1, "entity": None, "image": str(stray)},
            {"section": 0, "entity": None, "image": own2}]
    reel = [files[n] for n in "bcdef"]
    out = shorts.choose_photos(section=1, plan=plan, reel=reel, labels={}, want=6, clips=[own1, own2])
    assert out == [thing_clip, files["a"], placed_clip, files["b"], own1, files["c"]]     # a clip first, then alternating
    assert shorts.choose_photos(section=1, plan=plan, reel=reel[:1], labels={}, want=6, clips=[own1]) == [
        thing_clip, files["a"], placed_clip, files["b"], own1]                   # few photos: more clips fill in
    assert str(stray) not in shorts.choose_photos(section=1, plan=plan, reel=[], labels={}, want=9)
    later = shorts.choose_photos(section=1, plan=plan, reel=reel, labels={}, want=4, clips=[own1],
                                 avoid={thing_clip, files["a"]})
    assert later[0] == placed_clip and thing_clip not in later


def test_fill_vertical_covers_the_frame_with_room_to_pan(tmp_path):
    from PIL import Image
    for size, across in (((1600, 900), True), ((800, 2400), False), ((1000, 1000), True), ((540, 960), True)):
        src = tmp_path / f"{size[0]}x{size[1]}.jpg"; Image.new("RGB", size, (200, 100, 50)).save(src)
        out = shorts.fill_vertical(str(src), str(tmp_path / "c.jpg"), width=540, height=960, scale=2.0)
        with Image.open(out) as im:
            w, h = im.size
            assert w >= 1080 and h >= 1920
            long_, frame = (w, 1080) if across else (h, 1920)
            assert (h == 1920) if across else (w == 1080), size
            assert frame * (1 + shorts.PAN_ROOM) - 2 <= long_ <= frame * (1 + shorts.PAN) + 2, size
            assert im.getpixel((w // 2, 5))[0] > 150 and im.getpixel((5, h - 5))[0] > 150       # no letterbox anywhere


def test_pan_cmd_glides_a_frame_sized_window():
    cmd = " ".join(shorts.pan_cmd("c.jpg", "o.mp4", seconds=4, width=540, height=960, fps=25))
    assert "crop=1080:1920:x='(iw-ow)*n/99':y='(ih-oh)*n/99'" in cmd and "scale=540:960" in cmd and "-frames:v 100" in cmd
    back = " ".join(shorts.pan_cmd("c.jpg", "o.mp4", seconds=4, width=540, height=960, fps=25, forward=False))
    assert "x='(iw-ow)*(1-n/99)'" in back


def test_cover_vertical_keeps_portrait_photos_below_the_title(tmp_path):
    from PIL import Image
    src = tmp_path / "tall.jpg"; Image.new("RGB", (800, 1600), (250, 250, 250)).save(src)
    out = shorts.cover_vertical(str(src), str(tmp_path / "c.jpg"), width=540, height=960, scale=2.0)
    with Image.open(out) as im:
        col = [im.getpixel((540, y))[0] for y in range(0, im.height, 8)]
    bright = [i * 8 for i, v in enumerate(col) if v > 200]
    assert min(bright) / 1920 >= 0.27 and max(bright) / 1920 <= 0.73


# ---------------------------------------------------------------- noslop

def test_short_prompts_carry_the_style_rules_and_fallback_titles_are_not_faux_insight():
    from sof import noslop
    llm = FakeLLM({"section": 0, "hook_title": "x", "narration": "The city sits on 118 islands. " * 6})
    shorts.write_short(llm, topic="Venice", sections=SECTIONS, words=40, model="fast")
    assert "STYLE RULES" in llm.calls[0][0] and "{{style}}" not in llm.calls[0][0]
    assert "THE NARRATOR" not in llm.calls[0][0]            # the Shorts voice is brighter; only the rules apply
    for t in shorts.FALLBACK_TITLES:
        assert not noslop.lint(t.format(s="Venice"), mode="sleep").hard


def test_short_narration_is_rewritten_once_when_the_lint_flags_it():
    sloppy = ("Venice is not a city. It is a miracle. The posts were driven into the mud in the 1400s. "
              "Without oxygen the wood hardened. Here's the thing: it still stands.")
    clean = ("Venice rests on wooden posts driven into the mud in the 1400s. Without oxygen the wood hardened. "
             "The city still stands on them today.")

    class LLM(FakeLLM):
        def generate_json(self, prompt, **kw):
            self.calls.append((prompt, kw))
            if "PARAGRAPH id=0" in prompt:
                return {"paragraphs": [{"id": 0, "text": clean}]}
            return self.data

    llm = LLM({"section": 0, "hook_title": "Venice Stands on Wooden Posts", "narration": sloppy})
    out = shorts.write_short(llm, topic="Venice", sections=SECTIONS, words=60, model="fast")
    assert out["narration"].startswith("Venice rests on wooden posts") and "miracle" not in out["narration"]
    assert len(llm.calls) == 2 and llm.calls[1][1]["temperature"] == 0.2 and llm.calls[1][1]["model"] == "fast"
    assert "binary_contrast" in llm.calls[1][0] and "throat_clearing" in llm.calls[1][0]


def test_short_narration_survives_a_failing_editor():
    sloppy = "Venice is not a city. It is a miracle. The posts were driven into the mud in the 1400s. The wood hardened."

    class LLM(FakeLLM):
        def generate_json(self, prompt, **kw):
            if "PARAGRAPH id=0" in prompt:
                raise RuntimeError("editor down")
            return self.data

    out = shorts.write_short(LLM({"section": 0, "hook_title": "t", "narration": sloppy}), topic="Venice",
                             sections=SECTIONS, words=60, model="fast")
    assert out["narration"].startswith("Venice is not a city.")


def test_caption_png_is_small_and_has_no_box_behind_the_words(tmp_path):
    """Gian 2026-11-16: smaller subtitles, no translucent background."""
    from PIL import Image
    out = shorts.caption_png("Lance steps through a cellar door and never answers when Nora calls.", str(tmp_path / "c.png"),
                             width=1080, height=1920)
    a = Image.open(out).getchannel("A")
    left, top, right, bottom = a.getbbox()
    assert bottom - top < 1920 * 0.11                 # three lines at 50 px; was four at 65 px inside a pill (~0.19)
    hist = a.crop((left, top, right, bottom)).histogram()
    inside = (right - left) * (bottom - top)
    assert hist[0] > inside * 0.15                    # see-through between the letters: a pill would fill the block
    assert hist[120] < inside * 0.02                  # and no flat alpha-120 fill
    assert shorts.CAPTION_SCALE < 0.03


def test_build_video_draws_no_title_band_by_default(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(shorts.tts, "duration_seconds", lambda a: 4.0)
    monkeypatch.setattr(shorts, "fill_vertical", lambda p, o, **k: o)
    monkeypatch.setattr(shorts, "title_png", lambda *a, **k: seen.setdefault("title", "title.png"))
    monkeypatch.setattr(shorts.render, "run", lambda cmd, timeout=0: seen.__setitem__("cmd", cmd))
    shorts.build_video(photos=["a.jpg"], narration="One fact.", audio="a.wav", work=tmp_path, title="A Hook", brand="B",
                       width=1080, height=1920, fps=30)
    assert "title" not in seen and "title.png" not in " ".join(seen["cmd"])
    shorts.build_video(photos=["a.jpg"], narration="One fact.", audio="a.wav", work=tmp_path, title="A Hook", brand="B",
                       width=1080, height=1920, fps=30, title_band=True)
    assert "title.png" in " ".join(seen["cmd"])


def test_blow_and_mind_are_ordinary_words_in_a_title_and_only_the_hype_phrase_is_banned(caplog):
    from sof import seo
    # 2026-12-06: the Orion Nebula Short about starlight driving the gas away went out as a fallback title.
    for ok in ("How Starlight Will Blow Orion's Gas Away", "Why Trade Winds Blow Toward the Equator",
               "How the Sleeping Mind Sorts the Day"):
        assert shorts.clean_hook_title(ok, "Orion Nebula") == ok
        assert seo.clean_hook(ok) == ok
    with caplog.at_level("WARNING", logger="sof.shorts"):
        for hype in ("Mind-Blowing Facts About the Orion Nebula", "This Nebula Will Blow Your Mind Tonight",
                     "Mindblowing Size of the Orion Nebula"):
            assert shorts.clean_hook_title(hype, "Orion Nebula") in [t.format(s=seo.subject_phrase("Orion Nebula"))
                                                                      for t in shorts.FALLBACK_TITLES]
            assert seo.clean_hook(hype) == ""
    assert "rejected (banned:" in caplog.text


def test_a_ten_word_title_under_sixty_characters_is_kept():
    # Hagia Sophia, 2026-12-07: a 10-word, 51-character title was replaced by "One Strange Fact About Hagia Sophia"
    from sof import seo
    ok = "How Hagia Sophia's Round Dome Sits on a Square Room"
    assert shorts.clean_hook_title(ok, "Hagia Sophia") == ok
    fallbacks = [t.format(s=seo.subject_phrase("Hagia Sophia")) for t in shorts.FALLBACK_TITLES]
    assert shorts.clean_hook_title("How the Great Round Dome of Hagia Sophia Sits on a Square Room Below", "Hagia Sophia") in fallbacks
    assert shorts.clean_hook_title("A B C D E F G H I J K L M", "Hagia Sophia") in fallbacks
