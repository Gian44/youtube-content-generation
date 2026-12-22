import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dx  # noqa: E402,F401
from dx import figures, pipeline, scenes, video, writer  # noqa: E402
from dx.config import Config  # noqa: E402


def test_every_pose_and_face_renders(tmp_path):
    els = "".join(f"<fig x='{100 + i * 100}' y='500' pose='{p}' face='{f}'/>"
                  for i, (p, f) in enumerate(zip(figures.POSES, list(figures.FACES) * 3)))
    svg = scenes.compose(scenes.parse_body(els), width=1920, height=1080, upto=1, variant=1, seed=0)
    scenes.render_png(svg, str(tmp_path / "a.png"), width=480, height=270)
    assert (tmp_path / "a.png").stat().st_size > 1000


def test_check_rejects_bad_drawings():
    assert scenes.check("<script>x</script>", width=1080, height=1920)
    assert scenes.check("<text x='1' y='1'>one two three four five six seven eight nine</text><circle r='3'/>", width=1080, height=1920)
    assert scenes.check("<text x='1' y='9'>only</text>", width=1080, height=1920)
    assert scenes.check("<circle cx='5' cy='5' r='3'", width=1080, height=1920)
    assert scenes.check("<fig x='540' y='1400' pose='think'/>", width=1080, height=1920) is None


def test_event_handlers_are_stripped():
    kids = scenes.parse_body("<circle cx='1' cy='1' r='1' onload='x()' style='a'/>")
    assert "onload" not in kids[0].attrib and "style" not in kids[0].attrib


def test_reveals_and_frame_plan():
    kids = scenes.parse_body("<fig x='1' y='1'/><g data-at='0.5'><circle r='2'/></g>")
    assert scenes.reveal_times(kids) == [0.0, 0.5]
    states = [(0.0, ["a0", "a1", "a2"]), (0.5, ["b0", "b1", "b2"])]
    plan = video.frame_plan(states, 2.0)
    assert len(plan) == 16 and plan[0][0] == "a0" and plan[7][0].startswith("a") and plan[8][0].startswith("b")
    assert abs(sum(d for _, d in plan) - 2.0) < 1e-6


def test_hidden_layer_not_drawn_before_its_time():
    kids = scenes.parse_body("<circle cx='1' cy='1' r='1'/><g data-at='0.6'><rect id='zzhidden' width='2' height='2'/></g>")
    assert "zzhidden" not in scenes.compose(kids, width=10, height=10, upto=0.5, variant=0, seed=0)
    assert "zzhidden" in scenes.compose(kids, width=10, height=10, upto=0.6, variant=0, seed=0)


def test_long_day_rule():
    assert pipeline.is_long_day(date(2026, 11, 26), 2)
    assert not pipeline.is_long_day(date(2026, 11, 27), 2)
    assert pipeline.is_long_day(date(2026, 11, 28), 2)


def test_chapters_need_three_and_start_at_zero():
    s = writer.Script(kind="long", question="q", title="t", hook="h", sections=["A", "B", "C"],
                      scenes=[writer.Scene(say="x", section=k) for k in (0, 0, 1, 1, 2)])
    out = pipeline.chapters(s, [0, 8, 20, 30, 45])
    assert out.splitlines() == ["0:00 A", "0:20 B", "0:45 C"]


def test_fallback_svg_is_valid():
    for kind, (w, h) in (("long", (1920, 1080)), ("short", (1080, 1920))):
        assert scenes.check(writer.fallback_svg(kind, 1), width=w, height=h) is None


def test_build_needs_scenes():
    raw = {"title": "T", "sections": [{"heading": "H", "scenes": [{"say": f"line {i}"} for i in range(5)]}]}
    s = writer.build("short", "q", raw, "c")
    assert len(s.scenes) == 5 and s.words == 10
    back = writer.Script.from_dict(s.to_dict())
    assert back.scenes[2].say == "line 2"


def test_auto_view_zooms_small_drawings_and_keeps_full_ones():
    small = scenes.parse_body("<circle cx='540' cy='960' r='150' fill='#f6c343'/>")
    v = scenes.auto_view(small, width=1080, height=1920)
    assert v and abs(v[2] - 540) < 1 and abs(v[3] / v[2] - 1920 / 1080) < 1e-6      # capped at 2x
    full = scenes.parse_body("<rect x='20' y='20' width='1040' height='1880' fill='#58a65c'/>")
    assert scenes.auto_view(full, width=1080, height=1920) is None


def test_writer_font_is_replaced():
    kids = scenes.parse_body("<text x='1' y='1' font-family='Arial'>hi</text>")
    out = scenes.compose(kids, width=10, height=10, upto=1, variant=0, seed=0)
    assert "Arial" not in out and scenes.FONT in out


def test_recent_run_is_a_time_window():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 25, 21, 30, tzinfo=timezone.utc)
    assert not pipeline.recent_run([{"kind": "short", "date": "2026-11-25", "at": "2026-11-25T13:00:00Z"}], "short", now=now)
    assert pipeline.recent_run([{"kind": "short", "date": "2026-11-25", "at": "2026-11-25T14:00:00Z"}], "short", now=now)
    assert not pipeline.recent_run([{"kind": "long", "date": "2026-11-25", "at": "2026-11-25T21:00:00Z"}], "short", now=now)
    assert pipeline.recent_run([{"kind": "short", "date": "2026-11-25"}], "short", now=now)


def test_long_video_is_due_by_age_not_by_date():
    from datetime import datetime, timezone
    rows = [{"kind": "short", "at": "2026-11-30T02:47:18Z"}, {"kind": "long", "date": "2026-11-28", "at": "2026-11-28T20:51:00Z"}]
    at = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)  # noqa: E731
    assert not pipeline.long_due(rows, now=at("2026-11-29T21:14:00"), every=2)      # a day later: not yet
    assert pipeline.long_due(rows, now=at("2026-11-30T21:00:00"), every=2)          # the slot, 8 h late
    assert pipeline.long_due(rows, now=at("2026-12-01T04:00:00"), every=2)          # the slot, 15 h late, past midnight
    assert pipeline.long_due([], now=at("2026-12-01T04:00:00"), every=2)
    assert pipeline.long_due([{"kind": "long", "date": "2026-11-28"}], now=at("2026-11-30T13:11:00"), every=2)


def test_a_repeated_question_is_caught():
    used = ["Why can't we tickle ourselves?", "Why you can't tickle yourself", "Why is the sky blue, when violet light scatters even more?",
            "Why do we yawn, and why is it contagious?"]
    assert pipeline.too_close("Why can't you tickle yourself?", used)
    assert pipeline.too_close("Why is the sky blue and not violet?", used)
    assert pipeline.too_close("Why is the sunset red?", used) is None
    assert pipeline.too_close("Why do cats purr?", used) is None
    assert pipeline.too_close("Why do your fingers get wrinkly in the bath?", used) is None


class _FakeLLM:
    def __init__(self, answers):
        self.answers, self.prompts = list(answers), []

    def generate_json(self, prompt, **kw):
        self.prompts.append((prompt, kw))
        return self.answers.pop(0)


def test_question_picker_offers_several_and_names_no_ready_made_question():
    llm = _FakeLLM([{"questions": [{"question": "Why do your ears pop on a plane?", "category": "a"},
                                   {"question": "Why does ice float?", "category": "b"}, "Why is the sky dark at night?"]}])
    got = writer.pick_questions(llm, kind="short", categories=["a", "b", "c"], used=["Why do we yawn?"], seed="s")
    assert [g["question"] for g in got] == ["Why do your ears pop on a plane?", "Why does ice float?", "Why is the sky dark at night?"]
    prompt = llm.prompts[0][0]
    assert "Why do we yawn?" in prompt
    for old in ("goosebumps", "Mariana", "tickle"):
        assert old not in prompt
    # the old single answer still works
    assert writer.pick_questions(_FakeLLM([{"question": "Why X?", "category": "a"}]), kind="short", categories=["a"], used=[], seed="s")[0]["question"] == "Why X?"


def test_first_new_skips_repeats():
    used = ["Why do your ears pop on a plane?", "What would happen if you fell into the Mariana Trench?"]
    cands = [{"question": "Why do your ears pop when you go up or down a mountain, not just on a plane?", "category": "a"},
             {"question": "What would happen if you fell into the Mariana Trench?", "category": "a"},
             {"question": "Why does ice float?", "category": "b"}]
    assert pipeline.first_new(cands, used)["question"] == "Why does ice float?"
    assert pipeline.first_new(cands[:2], used) is None


def test_long_video_is_a_list_of_twelve_minutes_or_more():
    cfg = Config()
    assert cfg.long_format == "list" and cfg.long_words[0] >= 1800 and cfg.long_words[1] <= 2100 and 0 < cfg.max_long_seconds < 900
    llm = _FakeLLM([{"questions": [{"question": "Everyday things invented by accident", "category": "a"}]}])
    writer.pick_questions(llm, kind="long", categories=["a"], used=[], seed="s", long_format=cfg.long_format)
    assert "LIST" in llm.prompts[0][0] and "list frames" in llm.prompts[0][0]
    llm = _FakeLLM([{"sections": [{"heading": "x", "scenes": [{"say": "y"}]}]}])
    writer.write_script(llm, kind="long", question="Everyday things invented by accident", words_min=1800, words_max=2100, long_format="list")
    p, kw = llm.prompts[0]
    assert "6 to 8 items" in p and "1800-2100 words" in p and "12-14 minute" in p and kw["max_tokens"] == 12000
    llm = _FakeLLM([{"sections": [{"heading": "x", "scenes": [{"say": "y"}]}]}])
    writer.write_script(llm, kind="long", question="Why?", words_min=1350, words_max=1700, long_format="question")
    assert "8-10 minute" in llm.prompts[0][0]
    llm = _FakeLLM([{"sections": [{"heading": "", "scenes": [{"say": "y"}]}]}])
    writer.write_script(llm, kind="short", question="Why?", words_min=105, words_max=140)
    assert "YouTube Short" in llm.prompts[0][0] and llm.prompts[0][1]["max_tokens"] == 8000


def test_a_list_video_is_titled_as_the_list():
    sc = [writer.Scene(say="x", section=k) for k in range(6)]
    script = writer.Script(kind="long", question="What-if scenarios with surprisingly solid answers", title="What If You Dug a Tunnel Through the Earth?",
                           hook="h", scenes=sc, sections=["A tunnel through Earth", "No Moon", "Earth stops", "Everyone jumps", "Oceans vanish", "The Sun goes out"])
    llm = _FakeLLM([{"title": "t", "description": "d", "tags": []}])
    writer.metadata(llm, script, long_format="list")
    p = llm.prompts[0][0]
    assert "LIST video" in p and "What-if scenarios" in p and "No Moon; Earth stops" in p and "never\none item alone" in p
    llm = _FakeLLM([{"title": "t", "description": "d", "tags": []}])
    short = writer.Script(kind="short", question="Why?", title="Why?", hook="h", scenes=sc[:4], sections=[""])
    writer.metadata(llm, short)
    assert "LIST" not in llm.prompts[0][0]


def test_a_long_video_never_goes_over_the_fifteen_minute_upload_limit(tmp_path):
    # 2026-12-04, run 47423176401: 2,246 words came out at 15.7 min and YouTube abandoned the upload
    assert video.squeeze_factor(743.0, 885.0, 1.12) == 1.0
    f = video.squeeze_factor(942.0, 885.0, 1.12)
    assert 1.06 < f < 1.07 and 942.0 / f <= 885.0 + 1e-6
    with pytest.raises(RuntimeError):
        video.squeeze_factor(1100.0, 885.0, 1.12)
    assert video.squeeze_factor(5000.0, 0, 1.12) == 1.0
    src = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=4", str(src)], check=True)
    out = video.pad_audio(str(src), str(tmp_path / "p.wav"), 4.35 / 1.1, tempo=1.1)
    got = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                               capture_output=True, text=True).stdout)
    assert abs(got - 4.35 / 1.1) < 0.02


# --- ElevenLabs Shorts voice (2026-12-05) -------------------------------------------------------------------

class _Resp:
    def __init__(self, status=200, js=None, content=b""):
        self.status_code, self._js, self.content, self.text = status, js, content, ""

    def json(self):
        return self._js

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _Client:
    def __init__(self, left, fail_at=None):
        self.left, self.fail_at, self.posts = left, fail_at, []

    def get(self, url, **kw):
        return _Resp(js={"character_limit": 60000, "character_count": 60000 - self.left})

    def post(self, url, **kw):
        self.posts.append(kw["json"])
        if self.fail_at is not None and len(self.posts) > self.fail_at:
            return _Resp(status=401)
        return _Resp(content=b"ID3fake")


def _eleven(tmp_path, client, floor=1000):
    from dx import eleven
    return eleven.synthesize(["One two.", "Three four.", "Five."], str(tmp_path / "e"), key="k", voice_id="v",
                             model="m", settings={"speed": 1.0}, floor=floor, client=client)


def test_eleven_speaks_every_scene_with_context(tmp_path):
    c = _Client(left=50000)
    paths, note = _eleven(tmp_path, c)
    assert paths and len(paths) == 3 and all(Path(p).read_bytes() == b"ID3fake" for p in paths)
    assert c.posts[1]["previous_text"] == "One two." and c.posts[1]["next_text"] == "Five."
    assert "next_text" not in c.posts[2]


def test_eleven_respects_the_floor(tmp_path):
    c = _Client(left=1010)
    paths, note = _eleven(tmp_path, c, floor=1000)
    assert paths is None and "floor" in note and not c.posts


def test_eleven_failure_leaves_no_half_voice(tmp_path):
    c = _Client(left=50000, fail_at=1)
    paths, note = _eleven(tmp_path, c)
    assert paths is None and not list((tmp_path / "e").glob("*.mp3"))


def test_eleven_without_key_falls_back(tmp_path):
    from dx import eleven
    paths, note = eleven.synthesize(["a"], str(tmp_path), key="", voice_id="v", model="m", settings={}, floor=0)
    assert paths is None and "ELEVENLABS_API_KEY" in note


def test_a_list_is_not_made_again_in_other_words():
    def row(q, title, cat, items):
        return {"kind": "long", "videos": [{"question": q, "title": title, "category": cat, "items": items}]}
    cats = [f"category number {i} (x)" for i in range(9)] + ["engineering projects and inventions that almost happened",
                                                               "your body's weird habits (yawning, hiccups)", "the ocean and its extremes"]
    rows = [row("Engineering projects that nearly happened, then got quietly cancelled", "Six Giant Engineering Projects That Quietly Died",
                "engineering projects and inventions that almost happened", ["Texas Super Collider", "Ice Aircraft Carrier"]),
            {"kind": "short", "videos": [{"question": "Why does ice float?", "title": "Why Ice Floats", "category": "the ocean and its extremes"}]},
            row("Everyday brain glitches", "7 Brain Glitches", "your body's weird habits", ["The Sleep Jolt", "texas super collider"])]
    rested = pipeline.rested_categories(cats, rows, 6)
    assert len(rested) == 10 and not any(c.startswith(("engineering", "your body")) for c in rested)
    assert "the ocean and its extremes" in rested                       # a Short does not rest a category
    assert pipeline.rested_categories(cats, rows, 1) == [c for c in cats if not c.startswith("your body")]
    assert pipeline.rested_categories(cats[-3:], rows, 6) == cats[-3:]   # never fewer than three to draw from
    assert pipeline.rested_categories(cats, rows, 0) == cats
    assert pipeline.lists_made(rows)[0] == ("Engineering projects that nearly happened, then got quietly cancelled"
                                            " (Six Giant Engineering Projects That Quietly Died)")
    assert pipeline.items_told(rows) == ["Texas Super Collider", "Ice Aircraft Carrier", "The Sleep Jolt"]

    llm = _FakeLLM([{"questions": [{"question": "Bridges that fell", "category": "a"}]}])
    writer.pick_questions(llm, kind="long", categories=["a", "b", "c"], used=[], seed="s", lists_made=pipeline.lists_made(rows))
    assert "Six Giant Engineering Projects That Quietly Died" in llm.prompts[0][0] and "different KIND" in llm.prompts[0][0]
    llm = _FakeLLM([{"questions": [{"question": "Why X?", "category": "a"}]}])
    writer.pick_questions(llm, kind="short", categories=["a"], used=[], seed="s", lists_made=["Old list"])
    assert "Old list" not in llm.prompts[0][0]

    llm = _FakeLLM([{"sections": [{"heading": "h", "scenes": [{"say": "x"}]}]}])
    writer.write_script(llm, kind="long", question="Bridges that fell", words_min=1800, words_max=2100, told=pipeline.items_told(rows))
    assert "Texas Super Collider; Ice Aircraft Carrier; The Sleep Jolt" in llm.prompts[0][0]
    llm = _FakeLLM([{"sections": [{"heading": "h", "scenes": [{"say": "x"}]}]}])
    writer.write_script(llm, kind="long", question="Bridges that fell", words_min=1800, words_max=2100)
    assert "earlier lists" not in llm.prompts[0][0]
