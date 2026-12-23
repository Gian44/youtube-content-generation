"""Tunables. Secrets come from the environment (GitHub Actions secrets); the sylusnix channel's own YouTube
client and token (``*_SYLUSNIX``) win over the shared ones."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field

from sof.config import Config as SofConfig

BRAND = "Doodle Why"


@dataclass
class Config:
    kind: str = "short"                 # "short" | "long"
    count: int = 2                      # Shorts per run (Claude 2026-11-25: 2 a day, 8 h apart)
    spacing_hours: float = 8.0
    long_every_days: int = 2            # one long video every second day (from 2026-11-26)
    force: bool = False                 # make a long video even on an off day / again today
    privacy: str = "public"
    smoke: bool = False
    skip_upload: bool = False
    work_dir: str = "work"
    ledger_path: str = "ledger.json"
    topics_path: str = "topics.yml"
    question: str | None = None         # force the question
    # 2026-12-05 (weekly review): the long video is a LIST of 6 to 8 items at 12-15 min. The first six long videos
    # (one question each, 8-9 min, 11-25 to 12-03) had 0 views each while the Shorts reached 200 to 1,070; the two
    # leaders of the niche post only lists of 12 to 18 min (ThePaintExplainer 42k-2.4M, EverythingProfessor 14k-210k
    # a video), the single-question channel read beside them 3.6k-7.5k. (1350, 1700) + long_format "question"
    # brings the old shape back.
    # 2026-12-05: measured on the first two lists, the voice with its breaths runs at 143-152 wpm, not 165: 2,246
    # words came out at 15.7 min and YouTube abandoned the upload ("Video is too long": the channel is not
    # phone-verified, so 15:00 is the limit; run 47423176401). 1,880 words gave 12.4 min.
    long_words: tuple = (1800, 2100)    # ≈ 12-14.5 min at ~148 wpm with the breaths
    max_long_seconds: float = 885.0     # hard stop under YouTube's 15:00 for unverified channels (0 = no limit)
    max_squeeze: float = 1.12           # a longer narration is sped up by at most this much to fit, else the run fails
    long_format: str = "list"           # "list" | "question"
    long_category_rest: int = 6         # a category is not drawn again for a list while one of the last 6 lists used it
    # (2026-12-21 "7 Giant Projects That Got Started, Then Quietly Died" was the 12-11 list again, one item included)
    short_words: tuple = (105, 140)     # ≈ 40-50 s
    batch_long: int = 7                 # scenes per drawing request
    batch_short: int = 9
    # Gian 2026-11-25: "use a different voice ... more suited for this kind of content". Claude's pick: an even
    # blend of Kokoro's two best-graded American men, am_michael (steady, ~115 Hz) and am_puck (lively, ~107 Hz):
    # a warm, curious male narrator like the genre's leaders, ~4.9 semitones of pitch movement on the test lines
    # (af_bella 2.7, am_michael alone 3.2), ~178 wpm. af_bella sounded like Block Quest Daily's kid narrator.
    voice: str = "am_michael:0.5,am_puck:0.5"
    speed_long: float = 1.0
    speed_short: float = 1.05
    gap_long: float = 0.35              # breath after each scene
    gap_short: float = 0.12
    # Gian 2026-12-05: the Shorts in ElevenLabs "Charlie" (deep, confident, energetic, Australian) on the expressive
    # model; the long videos stay on Kokoro. The key is shared (Starter plan, no overage billing): a Short uses it
    # only when the account keeps eleven_floor credits afterwards, else the whole Short is Kokoro.
    eleven_shorts: bool = True
    eleven_voice_id: str = "IKne3meq5aSn9XLyUdCD"     # Charlie
    eleven_model: str = "eleven_multilingual_v2"
    eleven_floor: int = 26000
    eleven_settings: dict = field(default_factory=lambda: {"stability": 0.45, "similarity_boost": 0.8, "style": 0.3,
                                                           "use_speaker_boost": True, "speed": 1.05})
    eleven_key: str = ""
    voice_used: str = ""                 # what actually spoke the last video (for the ledger)
    upload_check_seconds: int = 240
    sof: SofConfig = field(default_factory=SofConfig)

    @classmethod
    def from_env(cls, **overrides) -> "Config":
        cfg = cls()
        for k, v in overrides.items():
            if v is not None:
                setattr(cfg, k, v)
        for name in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
            if os.environ.get(f"{name}_SYLUSNIX"):
                os.environ[name] = os.environ[f"{name}_SYLUSNIX"]
        cfg.eleven_key = os.environ.get("ELEVENLABS_API_KEY", "").strip().lstrip("\ufeff")
        if os.environ.get("DX_ELEVEN_SHORTS", "").lower() in ("0", "false", "no"):
            cfg.eleven_shorts = False
        cfg.sof = SofConfig.from_env(minutes=150, skip_upload=cfg.skip_upload, work_dir=cfg.work_dir)
        cfg.sof.tts_backend = "kokoro"
        cfg.sof.kokoro_voice = cfg.voice
        cfg.sof.kokoro_lang = "en-us"
        cfg.sof.kokoro_speed = cfg.speed_long
        cfg.sof.kokoro_short_speed = cfg.speed_short
        cfg.sof.kokoro_sentence_pause = 0.3
        cfg.sof.kokoro_short_sentence_pause = 0.22
        cfg.sof.kokoro_clause_pause = 0.1
        if cfg.smoke:
            cfg.privacy = "unlisted"
        return cfg


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="sylusnix: stick-figure explainers (long videos and Shorts)")
    p.add_argument("--kind", choices=["short", "long"], default="short")
    p.add_argument("--count", type=int, default=None, help="Shorts to make (kind short)")
    p.add_argument("--question", default=None, help="force the question")
    p.add_argument("--force", action="store_true", help="long: ignore the every-second-day rule")
    p.add_argument("--privacy", choices=["public", "unlisted", "private"], default=None)
    p.add_argument("--smoke", action="store_true", help="unlisted, ledger untouched")
    p.add_argument("--skip-upload", action="store_true")
    p.add_argument("--work-dir", default="work")
    return p.parse_args(argv)
