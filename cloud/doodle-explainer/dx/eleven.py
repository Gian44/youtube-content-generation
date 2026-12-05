"""ElevenLabs voice for the Shorts (Gian 2026-12-05: "I like the australian voice" → Charlie).

The key is shared with its owner's own work (Starter plan, no usage-based billing), so every Short checks the live
balance first and is spoken by ElevenLabs only when the account would still have ``floor`` credits left afterwards.
Otherwise, or on any failure, ``synthesize`` returns None and the caller narrates the whole Short with Kokoro —
never a mix of voices inside one Short. Credits are charged per character of ``text`` (1 per character on
eleven_multilingual_v2); ``previous_text``/``next_text`` only steer the delivery across scene clips."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx

log = logging.getLogger("dx.eleven")
API = "https://api.elevenlabs.io/v1"


def credits_left(key: str, *, client=None) -> int:
    """Characters left in the current cycle (needs the key's User → Read permission)."""
    c = client or httpx
    r = c.get(f"{API}/user/subscription", headers={"xi-api-key": key}, timeout=20)
    r.raise_for_status()
    s = r.json()
    return int(s["character_limit"]) - int(s["character_count"])


def request_body(text: str, *, model: str, settings: dict, prev: str, nxt: str) -> dict:
    body = {"text": text, "model_id": model, "voice_settings": dict(settings)}
    if prev:
        body["previous_text"] = prev
    if nxt:
        body["next_text"] = nxt
    return body


def synthesize(texts: list[str], out_dir: str, *, key: str, voice_id: str, model: str, settings: dict,
               floor: int, client=None, tries: int = 3) -> tuple[list[str] | None, str]:
    """One mp3 per text. Returns (paths, note); paths is None when the caller should use its own voice."""
    if not key:
        return None, "no ELEVENLABS_API_KEY"
    need = sum(len(t) for t in texts)
    out = Path(out_dir)
    paths = [out / f"{i:04d}.mp3" for i in range(len(texts))]
    todo = sum(len(t) for t, p in zip(texts, paths) if not (p.exists() and p.stat().st_size > 0))
    try:
        left = credits_left(key, client=client)
    except Exception as exc:  # noqa: BLE001
        return None, f"balance check failed ({exc})"
    if left - todo < floor:
        return None, f"{left} credits left, this Short needs {todo}, floor {floor}"
    c = client or httpx
    out.mkdir(parents=True, exist_ok=True)
    try:
        for i, (text, p) in enumerate(zip(texts, paths)):
            if p.exists() and p.stat().st_size > 0:
                continue
            body = request_body(text, model=model, settings=settings,
                                prev=" ".join(texts[max(0, i - 2):i]), nxt=" ".join(texts[i + 1:i + 2]))
            for attempt in range(tries):
                r = c.post(f"{API}/text-to-speech/{voice_id}", params={"output_format": "mp3_44100_128"},
                           headers={"xi-api-key": key, "accept": "audio/mpeg"}, json=body, timeout=120)
                if r.status_code == 200 and r.content:
                    p.write_bytes(r.content)
                    break
                if r.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                    time.sleep(4 * (attempt + 1))
                    continue
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    except Exception as exc:  # noqa: BLE001 — never half ElevenLabs, half Kokoro
        for p in paths:
            p.unlink(missing_ok=True)
        return None, f"request failed ({exc})"
    return [str(p) for p in paths], f"{need} characters, {left - todo} credits left after"
