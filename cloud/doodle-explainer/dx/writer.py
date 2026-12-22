"""Everything the writer (Claude on Gian's subscription, via ``sof.llm``) is asked for: the question, the script,
a fact check, the drawings, the metadata.

Originality is the point of the channel (YouTube's 2026-10-01 Shorts change holds back channels that re-post other
creators' footage; sylusnix sank under it): every word is written fresh and every frame is drawn for the video. No
footage, photos or clips of anyone else, ever."""

from __future__ import annotations

import json
import logging
import random
import re
from dataclasses import dataclass, field

from dx import scenes

log = logging.getLogger("dx.writer")


class WriterError(RuntimeError):
    pass


CHANNEL_VOICE = """You write for a faceless YouTube channel of stick-figure explainers that answer questions everyone
has wondered about (why we yawn, myths that turned out true, engineering projects that almost happened). Tone: curious,
quick, dry humour, like a smart friend explaining at a party. Plain words, short sentences, concrete numbers and
examples. Second person is fine. Never padding, never "in this video", never "let's dive in", never "buckle up",
never "fascinating", "delve", "tapestry", "testament", "intricate". Facts must be well established and checkable;
when science is unsure, say so in one line instead of picking a side. No medical advice. Nothing about real private
people; real public figures only for documented public facts."""

STYLE_GUIDE = """DRAWING RULES (follow exactly)
- You write SVG ELEMENTS ONLY (no <svg> root, no <defs>, no <image>, no <style>, no filters, no scripts) for a canvas
  {w} wide and {h} tall, origin top-left, y down. The paper background is already there (cream). Use single quotes
  for every attribute value.
- People are ALWAYS <fig/> tags, never drawn by hand: <fig x='..' y='..' scale='..' pose='..' face='..' color='..' flip='0'/>
  x,y = the point on the ground between the feet. Height is about 210*scale. Typical scale {fig_scale}.
  poses: {poses}. faces: {faces}. color = the body line colour (use #2b6cb0 for the main character "the curious one",
  #c0392b for a second character, #1f1f1f for extras). flip='1' mirrors.
- Everything else is simple hand-drawn shapes: path, circle, ellipse, rect (rx for rounded), line, polygon, g.
  Ink #1f1f1f, stroke-width 6 (4 for small details), stroke-linecap='round', stroke-linejoin='round'.
  Flat fills from this palette only: #f6c343 yellow, #e8743b orange, #c0392b red, #2b6cb0 blue, #7fb3d5 light blue,
  #58a65c green, #a3d39c light green, #8e6c4a brown, #d9d2c3 grey, #ffffff white, #1f1f1f ink.
- Draw recognisable objects from a few shapes (a phone = rounded rect + screen; a sun = circle + short rays).
  Bold, simple, readable on a phone. Fill the frame: the main subject large, no big empty areas, nothing important
  within 40 units of an edge.{vertical}
- On-screen text: at most 6 words per scene, only labels, numbers or a one-word reaction ("ouch", "1,000x", "2.5 m").
  NEVER write the narration on screen. font-size at least {min_font}, font-weight='bold', fill='#1f1f1f'.
- Reveals: give an element (usually a <g>) data-at='0.3' to make it appear 30% into the scene, timed to the moment the
  narration names it. 1 to 3 reveals per scene. The figure(s) are visible from the start.
- Vary the composition from scene to scene: close-ups (scale 3-4 figure cut off by the frame bottom), wide shots,
  diagrams with arrows, before/after splits, a giant object next to a tiny figure.
"""


@dataclass
class Scene:
    say: str
    svg: str = ""
    section: int = 0


@dataclass
class Script:
    kind: str                      # "long" | "short"
    question: str
    title: str
    hook: str
    scenes: list[Scene]
    sections: list[str] = field(default_factory=list)
    description: str = ""
    tags: list[str] = field(default_factory=list)
    thumb_svg: str = ""
    category: str = ""

    @property
    def words(self) -> int:
        return sum(len(s.say.split()) for s in self.scenes)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["scenes"] = [s.__dict__ for s in self.scenes]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Script":
        d = dict(d)
        d["scenes"] = [Scene(**s) for s in d["scenes"]]
        return cls(**d)


def _canvas(kind: str) -> tuple[int, int]:
    return (1920, 1080) if kind == "long" else (1080, 1920)


def style_guide(kind: str) -> str:
    from dx import figures

    w, h = _canvas(kind)
    vertical = ("\n- VERTICAL phone frame, and use ALL of it: content spans y=220 to y=1560 (the bottom 360 has YouTube's"
                " buttons). Stack 2-3 big things vertically (an object on top, the figure below, a label between), never"
                " a small landscape picture in the middle with empty paper above and below. Objects at least 500 wide.") if kind == "short" else ""
    return STYLE_GUIDE.format(w=w, h=h, fig_scale="1.6 to 2.6" if kind == "long" else "2.2 to 3.4",
                              poses=", ".join(figures.POSES), faces=", ".join(figures.FACES), vertical=vertical,
                              min_font=48 if kind == "long" else 64)


# ------------------------------------------------------------------ question

def pick_questions(llm, *, kind: str, categories: list[str], used: list[str], seed: str, fast_model: str | None = None,
                   long_format: str = "list", n: int = 6, lists_made: list[str] | tuple = ()) -> list[dict]:
    """``n`` candidate questions, best first; the caller takes the first that repeats nothing already made.
    Several at once, and no ready-made example in the prompt: asked for one question with examples, the writer kept
    handing back the examples and its own old ones (the tickle question twice in November; on 2026-12-04 three
    repeats in a row cost the day's second Short)."""
    rng = random.Random(f"{seed}|{kind}")
    cats = rng.sample(categories, k=min(3, len(categories)))
    if kind == "short":
        want = "a 45-second Short"
        shape = "A Short is ONE narrow question with one clear payoff."
    elif long_format == "list":
        want = "a 13-minute list video"
        shape = ("The video is a LIST: 6 to 8 separate items that share one frame a viewer wants to click, each item a"
                 " small story with a surprising, solid answer. Give the frame as a plain phrase of 4 to 9 words that"
                 " names the kind of thing and what is surprising about all of them (things invented by accident,"
                 " beliefs that turned out true, places nobody may enter: that kind of frame, in your own words, on"
                 " today's categories). Broad enough for eight strong items, narrow enough that the title promises"
                 " something. Not a single question, and no number in it.")
    else:
        want = "a 9-minute explainer"
        shape = "One deep question, enough for nine minutes."
    if kind == "long" and long_format == "list" and lists_made:
        # the word check cannot see that "megaprojects that nearly got built, then quietly died" is "engineering
        # projects that nearly happened, then got quietly cancelled" (made twice, 2026-12-11 and 12-21)
        shape += ("\nLists this channel has already made. A new frame must be a different KIND of thing from every one of"
                  " these: the same list in other words, a bigger or narrower version of it, or a frame whose best items"
                  " would be the same ones, is a repeat:\n" + "\n".join("- " + f for f in lists_made[-40:]))
    prompt = f"""Propose {n} DIFFERENT {"list frames" if kind == "long" and long_format == "list" else "questions"} for {want} on the channel, best first.

Categories to draw from today: {", ".join(cats)}.
Good ones are things millions of people have idly wondered about, with a surprising, solid answer.
{shape}
Every one must be about a different subject from the others and from everything in this list (already made; a new
angle on the same subject counts as a repeat):
{chr(10).join("- " + u for u in used[-160:]) or "- (none yet)"}

Return JSON: {{"questions": [{{"question": "...", "category": "one of the categories"}}]}}"""
    out = llm.generate_json(prompt, system=CHANNEL_VOICE, max_tokens=900, model=fast_model)
    got = []
    for d in out.get("questions") or []:
        q = str((d or {}).get("question") or "").strip() if isinstance(d, dict) else str(d).strip()
        if q:
            got.append({"question": q, "category": str(d.get("category") or cats[0]) if isinstance(d, dict) else cats[0]})
    if not got and out.get("question"):                 # the old one-question answer
        got.append({"question": str(out["question"]).strip(), "category": str(out.get("category") or cats[0])})
    if not got:
        raise WriterError("no question returned")
    return got


def pick_question(llm, **kw) -> dict:
    return pick_questions(llm, **kw)[0]


# ------------------------------------------------------------------ script

def write_script(llm, *, kind: str, question: str, words_min: int, words_max: int, long_format: str = "list",
                 told: list[str] | tuple = ()) -> dict:
    if kind == "long" and long_format == "list":
        shape = f"""A {words_min // 150}-{words_max // 150} minute narrated LIST video, {words_min}-{words_max} words in total: 6 to 8 items, each
item its own section. A section's heading is the item's name (2-5 words, used as a YouTube chapter) and it has 7 to 11
scenes: what the thing is, the surprising part, the evidence or the story behind it, one concrete detail a viewer
will repeat to someone. Items must be really different from each other, each one well established and checkable.
Each scene = 1 to 3 sentences of narration (15-40 words) that one drawing can show.
Order: open on the second strongest item, end on the strongest. The very first scene is the hook: the most surprising
single fact of the whole list in under 12 seconds, then straight into item one. No introduction section, no
"number seven", no recap between items; one short bridging line at most. The last section ends on its payoff, then
one line inviting a comment (a question to the viewer, not "like and subscribe")."""
        schema = '{"title": "...", "hook": "...", "sections": [{"heading": "...", "scenes": [{"say": "..."}]}]}'
    elif kind == "long":
        shape = f"""A 8-10 minute narrated video, {words_min}-{words_max} words in total, in 5 to 8 sections.
Each section has a short heading (2-5 words, used as a YouTube chapter) and 5 to 9 scenes.
Each scene = 1 to 3 sentences of narration (15-40 words) that one drawing can show. The first scene is the hook
(the most surprising thing, in under 12 seconds); the last section ends on a satisfying payoff, then one line
inviting a comment (a question to the viewer, not "like and subscribe")."""
        schema = '{"title": "...", "hook": "...", "sections": [{"heading": "...", "scenes": [{"say": "..."}]}]}'
    else:
        shape = f"""A YouTube Short of {words_min}-{words_max} words, 6 to 9 scenes, each 1 to 2 sentences.
Scene 1 is the hook: the question or the surprising answer in under 3 seconds of speech. Build to one clear payoff;
the last line lands the answer or a twist (no "follow for more")."""
        schema = '{"title": "...", "hook": "...", "sections": [{"heading": "", "scenes": [{"say": "..."}]}]}'
    prompt = f"""{"Write the narration for a list video on: " if kind == "long" and long_format == "list" else "Write the narration for: "}{question}

{shape}
Title: under 60 characters, curiosity without lying, no clickbait caps, no emoji, no hashtags.{" It names the whole list, never one item alone." if kind == "long" and long_format == "list" else ""}
{_told_line(told) if kind == "long" and long_format == "list" else ""}Return JSON exactly in this shape: {schema}"""
    out = llm.generate_json(prompt, system=CHANNEL_VOICE, max_tokens=12000 if kind == "long" else 8000)
    if not out.get("sections"):
        raise WriterError("script has no sections")
    return out


def _told_line(told) -> str:
    """Items earlier lists already told (the Greenland shark, the immortal jellyfish and the Texas collider were each
    told twice by 2026-12-21, in lists with different frames)."""
    told = [t for t in told if t]
    if not told:
        return ""
    return ("Items the channel's earlier lists already told; none of them may be an item here, under any name: "
            + "; ".join(told[-150:]) + ".\n")


def fact_check(llm, script: dict) -> dict:
    """A second read by the writer with one job: find claims that are wrong or shaky and fix those lines only."""
    lines = [s["say"] for sec in script["sections"] for s in sec.get("scenes", [])]
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(lines))
    prompt = f"""You are a strict fact checker. Below are the narration lines of an explainer video.
Find every claim that is false, outdated, a popular myth presented as fact, or stated more confidently than the
evidence allows. For each, give a corrected line of similar length in the same tone. Leave good lines alone.

{numbered}

Return JSON: {{"fixes": [{{"line": <number>, "problem": "...", "new": "..."}}]}} (empty list if all is fine)."""
    out = llm.generate_json(prompt, max_tokens=4000)
    fixes = {int(f["line"]): str(f["new"]).strip() for f in out.get("fixes") or [] if str(f.get("line", "")).isdigit() and f.get("new")}
    k = 0
    for sec in script["sections"]:
        for s in sec.get("scenes", []):
            if k in fixes:
                log.info("fact fix line %d: %s → %s", k, s["say"][:60], fixes[k][:60])
                s["say"] = fixes[k]
            k += 1
    script["_fact_fixes"] = len(fixes)
    return script


# ------------------------------------------------------------------ drawings

def draw_batch(llm, *, kind: str, title: str, batch: list[Scene], context: str) -> list[str]:
    numbered = "\n".join(f"{i}. {s.say}" for i, s in enumerate(batch))
    prompt = f"""{style_guide(kind)}
VIDEO: {title}
{context}
Draw one scene for each narration line below. Each drawing must SHOW what the line says (a metaphor is fine), so a
viewer with the sound off still follows the idea.

{numbered}

Return JSON: {{"scenes": [{{"i": 0, "svg": "<fig x='...' .../> <path d='...' .../> ..."}}]}} with one entry per line, in order."""
    out = llm.generate_json(prompt, max_tokens=16000)
    got = {int(d.get("i", -1)): str(d.get("svg") or "") for d in out.get("scenes") or [] if isinstance(d, dict)}
    return [got.get(i, "") for i in range(len(batch))]


def fallback_svg(kind: str, n: int) -> str:
    """A plain scene when a drawing cannot be fixed: the curious one thinking (never a text card)."""
    w, h = _canvas(kind)
    poses = ["think", "shrug", "point_up"]
    y = h * 0.82 if kind == "long" else h * 0.72
    s = 2.4 if kind == "long" else 3.2
    return (f"<path d='M40,{y:.0f} Q{w / 2:.0f},{y - 14:.0f} {w - 40},{y:.0f}' stroke='#1f1f1f' stroke-width='6' fill='none' stroke-linecap='round'/>"
            f"<fig x='{w / 2:.0f}' y='{y:.0f}' scale='{s}' pose='{poses[n % 3]}' face='worried' color='#2b6cb0'/>"
            f"<g data-at='0.3'><circle cx='{w / 2 + 170 * s / 2.4:.0f}' cy='{y - 300 * s / 2.4:.0f}' r='{38 * s / 2.4:.0f}' fill='#f6c343' stroke='#1f1f1f' stroke-width='6'/></g>")


def draw_all(llm, script: Script, *, batch_size: int) -> int:
    """Fill ``scene.svg`` for every scene; a broken drawing is asked for once more, then falls back. Returns the
    number of fallbacks."""
    w, h = _canvas(script.kind)
    todo = [i for i, s in enumerate(script.scenes) if not s.svg]
    fallbacks = 0
    for start in range(0, len(todo), batch_size):
        idx = todo[start:start + batch_size]
        ctx = "Scenes before these: " + " / ".join(script.scenes[j].say[:80] for j in range(max(0, idx[0] - 2), idx[0]))
        for attempt in range(2):
            want = [i for i in idx if not script.scenes[i].svg]
            if not want:
                break
            try:
                svgs = draw_batch(llm, kind=script.kind, title=script.title, batch=[script.scenes[i] for i in want], context=ctx)
            except Exception as exc:  # noqa: BLE001
                log.warning("drawing batch failed: %s", exc)
                continue
            for i, svg in zip(want, svgs):
                why = scenes.check(svg, width=w, height=h) if svg else "missing"
                if why is None:
                    script.scenes[i].svg = svg
                else:
                    log.warning("scene %d drawing rejected (try %d): %s", i, attempt + 1, why)
        for i in idx:
            if not script.scenes[i].svg:
                script.scenes[i].svg = fallback_svg(script.kind, i)
                fallbacks += 1
        print(f"drawings {min(start + batch_size, len(todo))}/{len(todo)}", flush=True)
    return fallbacks


def draw_thumbnail(llm, script: Script) -> str:
    prompt = f"""{style_guide("long")}
Draw the THUMBNAIL for the video "{script.title}" (hook: {script.hook}).
One big, instantly readable idea: a large figure (scale 3 to 4.5) with an extreme expression reacting to one big
object, plus at most 4 words of text in font-size 130 or more, with a thick #1f1f1f outline look (draw the text
twice: first stroke='#1f1f1f' stroke-width='16', then fill='#ffffff' or '#f6c343' on top). High contrast, no clutter.
No data-at attributes.
Return JSON: {{"svg": "..."}}"""
    out = llm.generate_json(prompt, max_tokens=6000)
    svg = str(out.get("svg") or "")
    why = scenes.check(svg, width=1920, height=1080) if svg else "missing"
    if why:
        log.warning("thumbnail rejected: %s", why)
    return "" if why else svg


# ------------------------------------------------------------------ metadata

def metadata(llm, script: Script, *, fast_model: str | None = None, long_format: str = "list") -> dict:
    text = " ".join(s.say for s in script.scenes)[:3500]
    heads = [h for h in script.sections if h]
    is_list = script.kind == "long" and long_format == "list" and len(heads) >= 4
    # the first list video (2026-12-04, 7BKi6-gIqzM) was titled after its first item alone
    about = (f"""This is a LIST video. The list: {script.question}
Its {len(heads)} items: {"; ".join(heads)}
The title must name the whole list (what kind of things they are and what is surprising about all of them), never
one item alone; it may carry the count.
""" if is_list else "")
    prompt = f"""Write YouTube metadata for this {"video" if script.kind == "long" else "Short"}.
{about}Title idea: {script.title}
Narration: {text}

Return JSON: {{"title": "under 60 chars, curiosity, no clickbait caps, no emoji",
"description": "2-3 plain sentences on what the viewer learns (no hashtags, no links)",
"tags": ["8 to 12 search phrases"]}}"""
    out = llm.generate_json(prompt, system=CHANNEL_VOICE, max_tokens=800, model=fast_model)
    return {"title": str(out.get("title") or script.title)[:95], "description": str(out.get("description") or ""),
            "tags": [str(t)[:60] for t in out.get("tags") or []][:15]}


def build(kind: str, question: str, raw: dict, category: str) -> Script:
    sc: list[Scene] = []
    heads: list[str] = []
    for k, sec in enumerate(raw.get("sections") or []):
        heads.append(str(sec.get("heading") or "").strip())
        for s in sec.get("scenes") or []:
            say = re.sub(r"\s+", " ", str(s.get("say") or "")).strip()
            if say:
                sc.append(Scene(say=say, section=k))
    if len(sc) < 4:
        raise WriterError(f"only {len(sc)} scenes")
    return Script(kind=kind, question=question, title=str(raw.get("title") or question)[:95],
                  hook=str(raw.get("hook") or sc[0].say), scenes=sc, sections=heads, category=category)


def dump(script: Script) -> str:
    return json.dumps(script.to_dict(), ensure_ascii=False, indent=1)
