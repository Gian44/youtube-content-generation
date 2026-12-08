"""Shorts teasers: three ~50-second vertical clips per long video, pointing at it, one a day.

Why: a week-old channel gets almost no impressions on 3-hour long-form — YouTube has no watch history
to recommend it on. Shorts are the one surface where a new channel is shown to strangers, so every long
video now ships with a teaser: the single most surprising concrete fact from its own script, read by the
same narrator (a touch brighter), over 4–6 of the run's own photos and footage clips, with a spoken + written
pointer to the full video.

2026-10-19: the one Short per video out-reached the long videos ~6× (Rice Short 1.3K views vs 39 on the
long video), so each video now ships ``shorts_count`` (3) Shorts, each a different fact from a different
chapter, published ``shorts_spacing_hours`` (8 h) apart so the day's three Shorts never go online together.

Felix (Puello Media) 2026-11: footage instead of stills, every frame filled, much less text. So the 9:16 frame
is always filled — a footage clip cover-cropped and slowed, or a photo cover-cropped with a slow pan across it
(no small photo on a blurred letterbox any more) — the clips and photos alternate, the only words on screen are
a few emphasis words (``emphasis_overlays``), and the credits live in the Short's description, not on the frame.

Pipeline: pick fact (fast model, JSON) → TTS (~750 chars, ≈ $0.01) → emphasis words timed by character share
→ 1080×1920 pieces (clips, panned photos) → xfade → word overlays → mux → upload (public, scheduled
``shorts_delay_minutes`` after the long video is live).
Every step is best-effort from the pipeline's point of view: a failed Short never fails the long video.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sof import captions as cap_mod
from sof import footage, noslop, render, seo, tts
from sof.llm import LLM

log = logging.getLogger("sof.shorts")

SHORT_PROMPT = """You write 50-second YouTube Shorts for a calm "facts to fall asleep to" channel.
Each Short teases ONE long bedtime video by telling its single most surprising, concrete, true fact.

Subject of the long video: {{topic}}
What the long video covers, chapter by chapter (index: heading — how it opens):
{{chapters}}

Write the Short's narration: {{words}} words at most, plain spoken English, present tense where natural.
Rules:
- Choose a fact a stranger with no interest in the subject would still stop for: how something works, why
  something is the way it is, or what a person or an animal did. A bare measurement (a length, an area, a
  date, a count) is not such a fact on its own; a number may support the fact, it is not the fact.
- Line 1 is the hook and must work in the first two seconds: name the subject and state the
  surprising thing at once (a stranger decides to stay or swipe right there). Not a question, not "did you know", no hype words
  (insane, shocking, mind-blowing, secret), no exclamation marks, no emojis.
- Then 3-5 short sentences that unfold that ONE fact with concrete detail taken from the chapters above.
  Stay on one thread; do not list unrelated facts.
- Calm but awake: this is the channel's narrator speaking a little brighter than at bedtime.
- Do NOT write a sign-off or mention the long video; that line is added separately.
- Every sentence must be a complete sentence ending in a period.
- End on the fact's most concrete detail, not on a line that says why it matters or what it means.
{{style}}

Return JSON:
{"section": <index of the chapter the fact comes from>,
 "hook_title": "<4-9 words, Title Case: what the Short explains, worded so a scroller who has never thought about the subject wants the answer. Name the subject. Begin with How or Why when the fact is a mechanism or a cause, otherwise state the surprising thing plainly: 'How Venice Stays Up on Wooden Logs', 'Why the Moon Is Slowly Leaving Earth', 'Giant Pandas Live Alone on Six Mountains'. Never a bare measurement or date as the title ('Menkaure's Smallest Pyramid Has a 103.4 m Base', 'Machu Picchu Buildings Date to Around 1450'); a number belongs in the title only when the number itself is the surprise. Never a cryptic fragment ('Males Begin Without Sperm', 'Four Kilometers Below The Surface'); no clickbait words, no question marks>",
 "narration": "<the sentences, one paragraph>"}"""

SHORTS_PROMPT = """You write 50-second YouTube Shorts for a calm "facts to fall asleep to" channel.
Each Short teases ONE long bedtime video by telling one surprising, concrete, true fact from it.
Write {{count}} different Shorts for the same long video.

Subject of the long video: {{topic}}
What the long video covers, chapter by chapter (index: heading — how it opens):
{{chapters}}

Each Short's narration: {{words}} words at most, plain spoken English, present tense where natural.
Rules for every Short:
- Choose a fact a stranger with no interest in the subject would still stop for: how something works, why
  something is the way it is, or what a person or an animal did. A bare measurement (a length, an area, a
  date, a count) is not such a fact on its own; a number may support the fact, it is not the fact.
- Line 1 is the hook and must work in the first two seconds: name the subject and state the
  surprising thing at once (a stranger decides to stay or swipe right there). Not a question, not "did you know", no hype words
  (insane, shocking, mind-blowing, secret), no exclamation marks, no emojis.
- Then 3-5 short sentences that unfold that ONE fact with concrete detail taken from the chapters above.
  Stay on one thread; do not list unrelated facts.
- Calm but awake: this is the channel's narrator speaking a little brighter than at bedtime.
- Do NOT write a sign-off or mention the long video; that line is added separately.
- Every sentence must be a complete sentence ending in a period.
- End on the fact's most concrete detail, not on a line that says why it matters or what it means.
{{style}}
Across the {{count}} Shorts: each comes from a DIFFERENT chapter and tells a DIFFERENT fact with a
different hook shape (e.g. a mechanism, a cause, a person, an animal's habit). Best Short first.

Return JSON:
{"shorts": [{"section": <index of the chapter the fact comes from>,
             "hook_title": "<4-9 words, Title Case: what the Short explains, worded so a scroller who has never thought about the subject wants the answer. Name the subject. Begin with How or Why when the fact is a mechanism or a cause, otherwise state the surprising thing plainly: 'How Venice Stays Up on Wooden Logs', 'Why the Moon Is Slowly Leaving Earth', 'Giant Pandas Live Alone on Six Mountains'. Never a bare measurement or date as the title ('Menkaure's Smallest Pyramid Has a 103.4 m Base', 'Machu Picchu Buildings Date to Around 1450'); a number belongs in the title only when the number itself is the surprise. Never a cryptic fragment ('Males Begin Without Sperm', 'Four Kilometers Below The Surface'); no clickbait words, no question marks>",
             "narration": "<the sentences, one paragraph>"}, ...]}"""

CTA_LINE = "The full, hours-long version is on the channel. Put it on tonight, and sleep well."
CTA_LINES = (CTA_LINE,
             "There is a long version of this on the channel, made for falling asleep to.",
             "The long, slow version is on the channel, for when you want to drift off.")
FALLBACK_TITLES = ("One Strange Fact About {s}", "A Surprising Fact About {s}", "An Odd Detail About {s}")
# 2026-12-07: "blow" and "mind" alone are ordinary words ("How Starlight Will Blow Orion's Gas Away" was thrown
# away for a fallback title); only the hype phrase is banned.
HOOK_BANNED = re.compile(r"[!?#@\"“”]|\b(shocking|secrets?|insane|unbelievable|incredible|mind[- ]?blow\w*|"
                         r"blow\w*[- ](?:your|my|the)[- ]mind|you won't)\b", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+")
STYLE_BLOCK = noslop.style_block("sleep", voice=False)      # the Shorts narrator is brighter; the rules are the same


def despop(llm: LLM, narration: str, *, model: str, rounds: int = 1) -> str:
    """One targeted rewrite of a Short's narration if the lint flags it (never raises, never empties it)."""
    text = str(narration or "")
    if not text.strip() or rounds <= 0:
        return text
    res = noslop.polish(text, rewrite=lambda p: llm.generate_json(p, max_tokens=600, temperature=0.2, model=model),
                        mode="sleep", rounds=rounds, extra="This is a 50-second spoken teaser; keep it a single paragraph.")
    if res.rewritten:
        log.info("noslop short: %s → %s", res.before.summary(), res.after.summary())
    return res.text or text


# ---------------------------------------------------------------- 1. the fact (LLM)

def chapter_digest(sections: list[dict], *, chars: int = 500) -> str:
    rows = []
    for i, s in enumerate(sections):
        body = re.sub(r"\s+", " ", str(s.get("body") or "")).strip()
        rows.append(f"{i}: {str(s.get('heading') or '').strip()} — {body[:chars]}")
    return "\n".join(rows)


def clean_narration(text: str, *, max_words: int) -> str:
    """One paragraph of complete sentences, trimmed on a sentence boundary to ``max_words``."""
    sents = [s.strip() for s in _SENT.split(re.sub(r"\s+", " ", str(text or "")).strip()) if s.strip()]
    out, n = [], 0
    for s in sents:
        if not re.search(r"[.!?]$", s):
            s += "."
        s = s.replace("!", ".")
        w = len(s.split())
        if out and n + w > max_words:
            break
        out.append(s)
        n += w
    return " ".join(out)


HOOK_TITLE_MAX_WORDS = 12


def clean_hook_title(title: str, topic: str, *, fallback: int = 0) -> str:
    t = re.sub(r"\s+", " ", seo._clean(title)).strip(" .,:;-–—")
    # the prompt asks for 4-9 words; the hard limit is the 60 characters, so a tenth or eleventh short word is kept
    if not 3 <= len(t.split()) <= HOOK_TITLE_MAX_WORDS or len(t) > 60 or HOOK_BANNED.search(t):
        hit = HOOK_BANNED.search(t)
        log.warning("short title %r rejected (%s); using a fallback title", t,
                    f"banned: {hit.group(0)!r}" if hit else f"{len(t.split())} words, {len(t)} characters")
        return FALLBACK_TITLES[fallback % len(FALLBACK_TITLES)].format(s=seo.subject_phrase(topic))
    return t


def write_short(llm: LLM, *, topic: str, sections: list[dict], words: int, model: str) -> dict:
    """``{"section", "hook_title", "narration"}`` — narration ends with CTA_LINE."""
    prompt = (SHORT_PROMPT.replace("{{topic}}", topic).replace("{{words}}", str(words))
              .replace("{{chapters}}", chapter_digest(sections)).replace("{{style}}", STYLE_BLOCK))
    data = llm.generate_json(prompt, max_tokens=800, temperature=0.8, model=model)
    body = clean_narration(despop(llm, data.get("narration", ""), model=model), max_words=words)
    if len(body.split()) < 20:
        raise RuntimeError("short narration too thin")
    try:
        section = int(data.get("section", 0))
    except (TypeError, ValueError):
        section = 0
    return {"section": max(0, min(section, max(0, len(sections) - 1))),
            "hook_title": clean_hook_title(str(data.get("hook_title") or ""), topic),
            "narration": body + " " + CTA_LINE}


def write_shorts(llm: LLM, *, topic: str, sections: list[dict], words: int, model: str, count: int) -> list[dict]:
    """Up to ``count`` Shorts from one call, each from a different chapter with a different title; each
    narration ends with its own closing line (``CTA_LINES`` in turn). Thin or repeated items are dropped;
    raises only when none survive."""
    if count <= 1:
        return [write_short(llm, topic=topic, sections=sections, words=words, model=model)]
    prompt = (SHORTS_PROMPT.replace("{{topic}}", topic).replace("{{words}}", str(words)).replace("{{count}}", str(count))
              .replace("{{chapters}}", chapter_digest(sections)).replace("{{style}}", STYLE_BLOCK))
    data = llm.generate_json(prompt, max_tokens=700 * count, temperature=0.8, model=model)
    raw = data.get("shorts") if isinstance(data, dict) else data
    out: list[dict] = []
    seen_sections: set[int] = set()
    seen_titles: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        body = clean_narration(despop(llm, item.get("narration", ""), model=model), max_words=words)
        if len(body.split()) < 20:
            continue
        try:
            section = max(0, min(int(item.get("section", 0)), max(0, len(sections) - 1)))
        except (TypeError, ValueError):
            section = 0
        title = clean_hook_title(str(item.get("hook_title") or ""), topic, fallback=len(out))
        if section in seen_sections or title.lower() in seen_titles:
            continue
        seen_sections.add(section)
        seen_titles.add(title.lower())
        out.append({"section": section, "hook_title": title,
                    "narration": body + " " + CTA_LINES[len(out) % len(CTA_LINES)]})
        if len(out) >= count:
            break
    if not out:
        raise RuntimeError("no usable shorts in the model's answer")
    return out


# ---------------------------------------------------------------- 2. photos

def choose_photos(*, section: int, plan: list[dict] | None, reel: list[str], labels: dict[str, str],
                  want: int = 6, avoid: set[str] | frozenset = frozenset(), clips: list[str] | tuple = ()) -> list[str]:
    """Photos and footage clips for the Short, best first: the timeline's named-thing photos from the fact's
    chapter, then that chapter's other photos, then subject-labelled reel photos. Distinct files, ``want`` at most.
    Photos in ``avoid`` (used by the video's earlier Shorts) only fill in when nothing else is left.

    Footage (Felix 2026-11): the checked clips the timeline placed in that chapter, then the subject's own
    ``clips``; up to half the Short, alternating with the photos and opening on a clip."""
    out: list[str] = []
    vids: list[str] = []

    def add(p):
        if p and os.path.isfile(p) and p not in out and not footage.is_video(p):
            out.append(p)

    def add_clip(p):
        if p and footage.is_video(p) and p not in vids and os.path.isfile(p) and footage.window(p):
            vids.append(p)

    for r in plan or []:
        if int(r.get("section", -1)) == section and r.get("entity"):
            add(r.get("image"))
            add_clip(r.get("image"))
    for r in plan or []:
        if int(r.get("section", -1)) == section:
            add(r.get("image"))
            add_clip(r.get("image"))
    for p in reel:
        if labels.get(p) == "subject":
            add(p)
    for p in reel:
        add(p)
    for p in clips:
        add_clip(p)
    photos = [p for p in out if p not in avoid] + [p for p in out if p in avoid]
    vids = [p for p in vids if p not in avoid] + [p for p in vids if p in avoid]
    n_clips = min(len(vids), max(want // 2, want - len(photos)))
    pics = photos[:want - n_clips]
    mixed: list[str] = []
    for i in range(max(n_clips, len(pics))):
        mixed += vids[i:i + 1] if i < n_clips else []
        mixed += pics[i:i + 1]
    return mixed[:want]


# ---------------------------------------------------------------- 3. captions (timed by character share)

def _word_chunks(text: str, max_chars: int) -> list[str]:
    """``text`` cut at word boundaries into the fewest chunks of at most ``max_chars``, lengths evened out."""
    words = text.split()
    n = max(1, -(-len(text) // max_chars))
    while True:
        target = len(text) / n
        out, cur = [], ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if cur and (len(trial) > max_chars or (len(cur) >= target and len(out) < n - 1)):
                out.append(cur)
                cur = w
            else:
                cur = trial
        out.append(cur)
        if all(len(c) <= max_chars for c in out) or n >= len(words):
            return out
        n += 1


def caption_cues(narration: str, duration: float, *, max_chars: int = 70,
                 split_words: bool = False) -> list[tuple[float, float, str]]:
    """``(start, end, text)`` per cue. TTS pace is close to uniform per character, so each sentence
    gets its share of the audio by character count; long sentences are split at clause boundaries. With
    ``split_words`` a clause still longer than ``max_chars`` is cut at word boundaries too (short, readable chunks)."""
    sents = [s.strip() for s in _SENT.split(narration.strip()) if s.strip()]
    cues: list[str] = []
    for s in sents:
        if len(s) <= max_chars:
            cues.append(s)
            continue
        parts, cur = [], ""
        for piece in re.split(r"(?<=[,;:—])\s+", s):
            if cur and len(cur) + len(piece) + 1 > max_chars:
                parts.append(cur)
                cur = ""
            cur = f"{cur} {piece}".strip()
        if cur:
            parts.append(cur)
        if split_words:
            parts = [c for p in parts for c in (_word_chunks(p, max_chars) if len(p) > max_chars else [p])]
        cues.extend(parts)
    total = sum(len(c) for c in cues) or 1
    out, t = [], 0.0
    for c in cues:
        d = duration * len(c) / total
        out.append((round(t, 3), round(t + d, 3), c))
        t += d
    return out


def _font(size: int, bold: bool = True):
    from PIL import ImageFont
    paths = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
             "C:/Windows/Fonts/arialbd.ttf") if bold else render.CAPTION_FONTS
    return render._load_font(paths, size) or ImageFont.load_default(size=size)


def _wrap(d, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        trial = f"{cur} {w}".strip()
        if cur and d.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


CAPTION_SCALE = 0.026     # caption font size as a share of the frame height (50 px at 1920)
EMPHASIS_SCALE = 0.04     # an emphasis word (cc.textbudget) is one to three words, so it can be a little bigger
EMPHASIS_Y = 0.74         # its centre, as a share of the height: above the Shorts UI, clear of the subject


def caption_png(text: str, out: str, *, width: int, height: int, scale: float = CAPTION_SCALE, y: float = 0.79) -> str:
    """Centred captions over the picture (around ``y`` = 79 % down, above YouTube's Shorts bottom UI): white with a
    black outline and a soft drop shadow, nothing behind the words. Gian 2026-11-16, every channel's Shorts: "make the
    font of the subtitles smaller" (0.034 → 0.026 of the height) and "remove the transparent background the text is
    hovering over" (the dark pill) — the outline alone has to carry it over bright footage, so it is thicker."""
    from PIL import Image, ImageDraw

    size = max(30, round(height * scale))
    font = _font(size)
    im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    lines = _wrap(d, text, font, int(width * 0.82))
    lh = round(size * 1.25)
    block_h = lh * len(lines)
    y0 = round(height * y) - block_h // 2
    stroke, drop = max(3, round(size * 0.1)), max(2, round(size * 0.06))
    for i, line in enumerate(lines):
        x = (width - d.textlength(line, font=font)) / 2
        y = y0 + i * lh
        d.text((x + drop, y + drop), line, font=font, fill=(0, 0, 0, 150), stroke_width=stroke, stroke_fill=(0, 0, 0, 150))
        d.text((x, y), line, font=font, fill=(255, 255, 255, 255), stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
    im.save(out, "PNG")
    return out


def emphasis_overlays(cues: list[tuple[float, float, str]], tmp: Path, *, width: int, height: int,
                      duration: float | None = None, skip: set[str] | frozenset = frozenset(),
                      per_minute: float = 6.0) -> tuple[list[tuple[float, float, str]], list[str]]:
    """The few words a Short shows instead of full captions (Felix, Puello Media, 2026-11: "much less on-screen text,
    never repeat what the narrator is saying" — show "$14", not "Classic Cuban sandwich $14"). ``cues`` are the timed
    narration cues (``caption_cues`` or per-beat cues); returns ``(overlays, pngs)`` for ``overlay_cmd``: the key
    numbers and first-mentioned names picked by ``cc.textbudget``, one PNG each."""
    from cc import textbudget

    picked = textbudget.pick(textbudget.words_from_cues(cues), duration=duration, per_minute=per_minute, skip=skip)
    tmp.mkdir(parents=True, exist_ok=True)
    pngs = [caption_png(t, str(tmp / f"word_{i:03d}.png"), width=width, height=height, scale=EMPHASIS_SCALE, y=EMPHASIS_Y)
            for i, (_, _, t) in enumerate(picked)]
    log.info("on-screen words: %d overlays, %d words (%s)", len(picked), textbudget.shown_words(picked),
             ", ".join(t for _, _, t in picked) or "none")
    return picked, pngs


def title_lines(d, title: str, *, width: int, height: int, max_lines: int = 3) -> tuple[list[str], int]:
    """(lines, font size) for the title band: two lines at full size when they fit, else the font steps
    down, else a third line; only a title too long for three lines at the smallest size is cut, with "…"
    (2026-11-07: "… A Wooden Bird, 400 BC" lost its "BC" to a hard two-line cut)."""
    sizes = [max(36, round(height * f)) for f in (0.03, 0.027, 0.024)]
    max_w = int(width * 0.84)
    best: tuple[list[str], int] | None = None
    for limit in (2, max_lines):
        for size in sizes:
            lines = _wrap(d, title.upper(), _font(size), max_w)
            if len(lines) <= limit:
                return lines, size
            best = (lines, size)
    lines, size = best or ([title.upper()], sizes[-1])
    lines = lines[:max_lines]
    font, last = _font(size), lines[-1]
    while last and d.textlength(last + " …", font=font) > max_w:
        last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
    lines[-1] = last.rstrip(" ,;") + " …"
    return lines, size


def title_png(title: str, brand: str, out: str, *, width: int, height: int) -> str:
    """Persistent top band: the Short's title plus the channel name, under the Shorts' own top UI."""
    from PIL import Image, ImageDraw

    im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    lines, size = title_lines(d, title, width=width, height=height)
    font, small = _font(size), _font(max(24, round(height * 0.018)), bold=False)
    y = round(height * 0.12)
    for line in lines:
        x = (width - d.textlength(line, font=font)) / 2
        d.text((x + 2, y + 2), line, font=font, fill=(0, 0, 0, 200))
        d.text((x, y), line, font=font, fill=(255, 255, 255, 245))
        y += round(size * 1.2)
    x = (width - d.textlength(brand, font=small)) / 2
    d.text((x, y + 6), brand, font=small, fill=(255, 255, 255, 170))
    im.save(out, "PNG")
    return out


# ---------------------------------------------------------------- 4. video (pure command builders + orchestration)

def cover_vertical(src: str, dst: str, *, width: int, height: int, scale: float = 2.0) -> str:
    """Whole photo centred on a blurred, darkened fill of itself, at ``scale``× the frame (for zoompan)."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    tw, th = int(width * scale), int(height * scale)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        small = ImageOps.fit(im, (max(16, tw // 12), max(16, th // 12)), method=Image.BILINEAR)
        bg = ImageEnhance.Brightness(small.filter(ImageFilter.GaussianBlur(3)).resize((tw, th), Image.BILINEAR)).enhance(0.5)
        # Photo between the title band (ends ≈ 23 % down) and the captions (≈ 74 %), with room for the 8 %
        # push-in: 2026-10-19 a portrait photo at 52 % height centred at 44 % ran under the title.
        fg = ImageOps.contain(im, (int(tw * 0.96), int(th * 0.44)), method=Image.LANCZOS)
        bg.paste(fg, ((tw - fg.width) // 2, int(th * 0.50) - fg.height // 2))
        bg.save(dst, "JPEG", quality=92, subsampling=0)
    return dst


PAN = 0.35          # a photo pans across at most 35 % of the frame while it is on screen (≈ 1.4 px a frame at 1080)
PAN_ROOM = 0.12     # and at least 12 %: a photo shaped like the frame is enlarged a little to make room


def fill_vertical(src: str, dst: str, *, width: int, height: int, scale: float = 2.0) -> str:
    """The photo covering the whole frame, on a canvas ``scale``× the frame, longer than the frame along one axis
    (between ``PAN_ROOM`` and ``PAN``) for ``pan_cmd`` — Felix 2026-11: every frame filled, no small photo on a
    blurred letterbox. A landscape photo pans sideways across its middle, a tall one downwards. (``cover_vertical``,
    the letterbox, stays for the other channels' Shorts, cloud/common/cc/segments.py.)"""
    from PIL import Image, ImageOps

    tw, th = round(width * scale), round(height * scale)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        k = max(tw / im.width, th / im.height)
        across = im.width * k - tw >= im.height * k - th
        long_side, frame_side = (im.width * k, tw) if across else (im.height * k, th)
        k *= max(1.0, frame_side * (1 + PAN_ROOM) / long_side)
        w, h = max(tw, round(im.width * k)), max(th, round(im.height * k))
        cw, ch = (min(w, round(tw * (1 + PAN))), th) if across else (tw, min(h, round(th * (1 + PAN))))
        big = im.resize((w, h), Image.LANCZOS)
        left, top = (w - cw) // 2, (h - ch) // 2
        big.crop((left, top, left + cw, top + ch)).save(dst, "JPEG", quality=92, subsampling=0)
    return dst


def pan_cmd(canvas: str, out: str, *, seconds: float, width: int, height: int, fps: int, scale: float = 2.0,
            forward: bool = True) -> list[str]:
    """A frame-sized window gliding at constant speed across the ``fill_vertical`` canvas (``forward``: left to
    right / top to bottom). Cropped in 4:4:4 on the 2× canvas, so each step is half an output pixel."""
    frames = max(1, int(round(seconds * fps)))
    tw, th = round(width * scale), round(height * scale)
    share = f"n/{max(1, frames - 1)}" if forward else f"(1-n/{max(1, frames - 1)})"
    vf = (f"loop=loop=-1:size=1,fps={fps},format=yuv444p,crop={tw}:{th}:x='(iw-ow)*{share}':y='(ih-oh)*{share}',"
          f"scale={width}:{height}:flags=bicubic,setsar=1,format=yuv420p")
    return ["ffmpeg", "-y", "-v", "error", "-i", canvas, "-vf", vf, "-frames:v", str(frames), "-r", str(fps),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-an", "-map_metadata", "-1", out]


def clip_cmd(image: str, out: str, *, seconds: float, width: int, height: int, fps: int, zoom_end: float = 1.08) -> list[str]:
    frames = max(1, int(round(seconds * fps)))
    vf = (f"zoompan=z='1+{zoom_end - 1:g}*on/{max(1, frames - 1)}':d={frames}:"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps},setsar=1,format=yuv420p")
    return ["ffmpeg", "-y", "-i", image, "-vf", vf, "-frames:v", str(frames), "-r", str(fps), "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-an", "-map_metadata", "-1", out]


def overlay_cmd(reel: str, audio: str, out: str, *, cues: list[tuple[float, float, str]], cue_pngs: list[str],
                title_png_path: str | None, credit_png_path: str | None, duration: float, fps: int) -> list[str]:
    """Reel + timed caption PNGs (``enable=between``) + persistent title/credit PNGs + narration → MP4."""
    cmd = ["ffmpeg", "-y", "-i", reel]
    overlays = [p for p in (title_png_path, credit_png_path) if p] + list(cue_pngs)
    for p in overlays:
        cmd += ["-i", p]
    cmd += ["-i", audio]
    filters, prev, k = [], "[0:v]", 1
    for p in (title_png_path, credit_png_path):
        if p:
            filters.append(f"{prev}[{k}:v]overlay=0:0:format=auto[v{k}]")
            prev, k = f"[v{k}]", k + 1
    for (s, e, _), _p in zip(cues, cue_pngs):
        filters.append(f"{prev}[{k}:v]overlay=0:0:format=auto:enable='between(t,{s:.3f},{e:.3f})'[v{k}]")
        prev, k = f"[v{k}]", k + 1
    filters.append(f"{prev}format=yuv420p[vout]")
    cmd += ["-filter_complex", ";".join(filters), "-map", "[vout]", "-map", f"{k}:a", "-r", str(fps),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", "-t", f"{duration:.3f}",
            "-movflags", "+faststart", "-map_metadata", "-1", out]
    return cmd


def loudnorm_cmd(inp: str, out: str, pre: str = "") -> list[str]:
    """Shorts are watched on a phone speaker in daylight: louder than the bedtime narration. ``pre``: the
    voice's own filters (tts.post_filter)."""
    af = (pre.rstrip(",") + "," if pre else "") + "loudnorm=I=-16:TP=-1.5:LRA=11"
    return ["ffmpeg", "-y", "-i", inp, "-af", af, "-ar", "44100", "-b:a", "160k", out]


def build_video(*, photos: list[str], narration: str, audio: str, work: Path, title: str, brand: str,
                width: int, height: int, fps: int, crossfade: float = 0.5, name: str = "short",
                title_band: bool = False) -> str:
    """``work/<name>.mp4``: pieces of equal length over the audio — a footage clip (``.mp4``/``.webm`` in
    ``photos``) cut to its calm window and slowed, or a photo panned across — crossfaded, the emphasis words
    burned in. No credits on the frame (Felix 2026-11; they are in the Short's description). The hook title +
    channel name over the top of the picture only with ``title_band`` (off since 2026-11-16, Gian: "It is
    covering the entire short")."""
    tmp = work / f"{name}_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    duration = tts.duration_seconds(audio)
    if duration <= 0:
        raise RuntimeError("short narration has no duration")
    n = max(1, len(photos))
    per = (duration + crossfade * (n - 1)) / n
    clips = []
    for i, p in enumerate(photos):
        clip = str(tmp / f"clip_{i:02d}.mp4")
        if footage.is_video(p):
            skip, seconds, slow = footage.window(p) or (0.0, per, 1.0)
            render.run(render.cover_clip_cmd(p, clip, width=width, height=height, fps=fps, slow=max(slow, per / seconds),
                                             skip=skip, max_seconds=per), 600)
        else:
            canvas = fill_vertical(p, str(tmp / f"cover_{i:02d}.jpg"), width=width, height=height)
            render.run(pan_cmd(canvas, clip, seconds=per, width=width, height=height, fps=fps, forward=i % 2 == 0), 300)
        clips.append(clip)
    if len(clips) == 1:
        reel = clips[0]
    else:
        reel = str(tmp / "reel.mp4")
        render.run(render.xfade_chain_cmd(clips, [per] * len(clips), reel, crossfade=crossfade, fps=fps), 900)
    cues, pngs = emphasis_overlays(caption_cues(narration, duration), tmp, width=width, height=height, duration=duration)
    tpng = title_png(title, brand, str(tmp / "title.png"), width=width, height=height) if title_band else None
    out = str(work / f"{name}.mp4")
    render.run(overlay_cmd(reel, audio, out, cues=cues, cue_pngs=pngs, title_png_path=tpng, credit_png_path=None,
                           duration=duration, fps=fps), 900)
    return out


# ---------------------------------------------------------------- 5. metadata

def short_title(hook_title: str, topic: str) -> str:
    t = f"{hook_title} #Shorts"
    if len(t) > 100:
        t = f"{seo._clean(topic)[:80]} #Shorts"
    return t


def short_description(*, long_video_id: str, topic: str, category: str, hours: int, credit_lines: list[str],
                      credits_url: str = "") -> str:
    """``credits_url`` (the long video's credits page, which lists the Shorts' photos too) replaces the
    author list; without it the authors are named here, as before 2026-11-07."""
    p = seo.profile(category)
    lines = [f"Full video — {seo.hours_label(hours).lower()} of calm {p.phrase.lower()} about {seo._clean(topic)} to fall asleep to:",
             f"https://youtu.be/{long_video_id}", "",
             "Sleep On Facts: long, gentle, true narrations to drift off to. New long video several nights a week."]
    if credits_url:
        lines += ["", f"Photo and footage credits (authors and licences): {credits_url}"]
    elif credit_lines:                 # the frame carries no credits (Felix 2026-11): all of them must fit here
        lines += ["", "Credits: " + "; ".join(credit_lines)[:3000] + ". Licences: https://creativecommons.org/licenses/"]
    lines += ["", " ".join(["#Shorts", *seo.hashtags(topic, category)])]
    return seo._clean("\n".join(lines))[:4900]


def short_tags(topic: str, category: str) -> list[str]:
    return seo.build_tags(topic, category, ["shorts", "facts", "did you know", f"{topic.lower()} shorts"])


def short_publish_at(long_publish_at: str | None, *, delay_minutes: int, index: int = 0, spacing_hours: float = 24.0,
                     now: datetime | None = None) -> str | None:
    """Short ``index`` (0-based) goes live ``delay_minutes`` + ``index`` × ``spacing_hours`` after the long
    video, so its link never points at a private video and the channel posts one Short a day.
    Unscheduled long video (published at once) → the first Short publishes at once, the rest
    ``index`` × ``spacing_hours`` from ``now``."""
    step = timedelta(hours=max(0.0, float(spacing_hours)) * max(0, int(index)))
    if not long_publish_at:
        if index <= 0 or not step:
            return None
        base = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
        return seo.rfc3339(base + step)
    base = datetime.strptime(long_publish_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return seo.rfc3339(base + timedelta(minutes=max(0, int(delay_minutes))) + step)


# ---------------------------------------------------------------- 6. orchestration

def file_stem(index: int) -> str:
    """``short`` for the first Short (the name runs before 2026-10-19 used), then ``short2``, ``short3``…"""
    return "short" if index <= 0 else f"short{index + 1}"


def make(cfg, *, llm: LLM, work: Path, topic: str, sections: list[dict], plan: list[dict] | None, reel: list[str],
         labels: dict[str, str], index: int = 0, item: dict | None = None,
         avoid: set[str] | frozenset = frozenset(), clips: list[str] | tuple = ()) -> dict:
    """Write (unless ``item`` is given), voice and render one Short. Resumable: ``<stem>.json`` /
    ``<stem>.mp3`` / ``<stem>.mp4`` are reused when present (stem from :func:`file_stem`).
    Returns ``{"path", "narration", "hook_title", "section", "seconds", "photos", "index"}``."""
    stem = file_stem(index)
    meta_path = work / f"{stem}.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        meta = dict(item) if item else write_short(llm, topic=topic, sections=sections, words=cfg.shorts_words,
                                                   model=cfg.fast_model)
        meta_path.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    audio = work / f"{stem}.mp3"
    if not audio.exists():
        parts = tts.speak([meta["narration"]], str(work / f"{stem}_tts"), cfg, short=True)
        render.run(loudnorm_cmd(parts[0], str(audio), tts.post_filter(cfg)), 300)
    photos = choose_photos(section=int(meta.get("section", 0)), plan=plan, reel=reel, labels=labels,
                           want=cfg.shorts_photos, avoid=avoid, clips=clips)
    if not photos:
        raise RuntimeError("no photos for the short")
    out = work / f"{stem}.mp4"
    if not out.exists():
        build_video(photos=photos, narration=meta["narration"], audio=str(audio), work=work, title=meta["hook_title"],
                    brand=cfg.shorts_brand, width=cfg.shorts_width, height=cfg.shorts_height, fps=cfg.shorts_fps, name=stem)
    seconds = tts.duration_seconds(str(audio))
    meta.update({"path": str(out), "seconds": round(seconds, 1), "photos": photos, "index": index})
    return meta


def make_all(cfg, *, llm: LLM, work: Path, topic: str, sections: list[dict], plan: list[dict] | None, reel: list[str],
             labels: dict[str, str], count: int, clips: list[str] | tuple = ()) -> list[dict]:
    """``count`` Shorts for one long video: one model call writes them all (kept in ``shorts.json`` so a
    rerun neither pays for nor changes them), then each is voiced and rendered on its own. A Short that
    fails is skipped; raises only when none rendered."""
    plan_path = work / "shorts.json"
    if plan_path.exists():
        items = json.loads(plan_path.read_text(encoding="utf-8"))
    else:
        items = write_shorts(llm, topic=topic, sections=sections, words=cfg.shorts_words, model=cfg.fast_model,
                             count=max(1, int(count)))
        plan_path.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    items = items[:max(1, int(count))]
    if getattr(cfg, "tts_backend", "") == "gemini" and len(items) > 1 and not all(
            (work / f"{file_stem(i)}.mp3").exists() for i in range(len(items))):
        together = tts.speak_shorts_together([str(it.get("narration") or "") for it in items], str(work / "shorts_tts"), cfg)
        for i, part in enumerate(together or []):
            render.run(loudnorm_cmd(part, str(work / f"{file_stem(i)}.mp3"), tts.post_filter(cfg)), 300)
    metas: list[dict] = []
    used: set[str] = set()
    for i, item in enumerate(items):
        try:
            meta = make(cfg, llm=llm, work=work, topic=topic, sections=sections, plan=plan, reel=reel, labels=labels,
                        index=i, item=item, avoid=frozenset(used), clips=clips)
        except Exception as exc:  # noqa: BLE001 — one bad Short must not cost the others
            log.exception("short %d failed", i + 1)
            print(f"! short {i + 1} skipped ({exc})", flush=True)
            continue
        used.update(meta["photos"])
        metas.append(meta)
    if not metas:
        raise RuntimeError("no short rendered")
    return metas


def upload_short(yt, cfg, *, meta: dict, long_video_id: str, long_publish_at: str | None, topic: str, category: str,
                 hours: int, credit_rows: list[dict], index: int = 0, credits_url: str = "") -> tuple[str, str, str | None]:
    """Upload the rendered Short; returns ``(video_id, title, publish_at)``."""
    from sof import upload

    title = short_title(meta["hook_title"], topic)
    credit_lines = sorted({re.sub(r"^(Photo|Video): ", "", cap_mod.caption_text(r)) for r in credit_rows
                           if cap_mod.needs_credit(r)})
    desc = short_description(long_video_id=long_video_id, topic=topic, category=category, hours=hours, credit_lines=credit_lines,
                             credits_url=credits_url)
    publish_at = (short_publish_at(long_publish_at, delay_minutes=cfg.shorts_delay_minutes, index=index,
                                   spacing_hours=cfg.shorts_spacing_hours) if cfg.privacy == "public" else None)
    body = upload.video_body(title=title, description=desc, tags=short_tags(topic, category), privacy=cfg.privacy,
                             publish_at=publish_at)
    vid = upload.upload_video(yt, meta["path"], body, None)
    return vid, title, publish_at
