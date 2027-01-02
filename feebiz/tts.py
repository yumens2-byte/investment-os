"""feebiz/tts.py — 내레이션 합성과 자막 시간표 (DN2027_0156).

회차당 음성 호출은 1건이다. 호출 전에 원장에 추정액을 예약하고(실패하면 호출하지 않는다) 실측으로 정산한다.
합성 백엔드는 gen/nuna_weekly/backends/tts.py 를 재사용한다.
"""
from __future__ import annotations

import logging
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gen.nuna_weekly import secret_env
from gen.nuna_weekly.backends.tts import DummyTTS, GeminiTTSBackend, TTSError, probe_seconds

from . import config, ledger, topics
from .validate import substitute

VERSION = "1.1.0"
log = logging.getLogger("feebiz.tts")

SUBTITLE_MAX = 24


@dataclass(frozen=True)
class Voice:
    path: Path
    seconds: float        # 말이 끝나는 시각(뒤쪽은 무음)
    krw: float


def gemini_client(http_client: Any = None) -> Any:
    """자동 재시도를 끈 SDK 클라이언트. 재시도는 원장에 없는 중복 과금이 된다.

    google-genai 2.31.0 은 attempts=0 을 1 로 바꾸고(_api_client.py:624-625), interactions 는 그 1 을
    '재시도 횟수'로 써서 한 번 더 보낸다(_gaos/google_genai.py:160). -1 이어야 두 경로 모두 재시도가 없다.
    SDK 버전을 올리면 test_a5_gemini_is_called_once 로 다시 확인한다.
    """
    from google import genai
    from google.genai import types

    return genai.Client(api_key=secret_env.require("GEMINI_API_SUB_PAY_KEY"), http_options=types.HttpOptions(
        retry_options=types.HttpRetryOptions(attempts=-1), httpx_client=http_client))


def make_backend(dry: bool, http_client: Any = None) -> Any:
    return DummyTTS() if dry else GeminiTTSBackend(client=gemini_client(http_client), model=config.TTS_MODEL)


def spoken_text(copy: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    values = topics.display_values(facts, spoken=True)
    return "\n".join(substitute(s["narration"], values) for s in copy["scenes"])


def _split(text: str) -> list[str]:
    out, cur = [], ""
    for word in text.split(" "):
        cand = f"{cur} {word}".strip()
        if cur and (len(cand) > SUBTITLE_MAX or cur[-1] in ".?!"):
            out.append(cur)
            cur = word
        else:
            cur = cand
    return [*out, cur] if cur else out


def subtitles(copy: Mapping[str, Any], facts: Mapping[str, Any], seconds: float) -> list[tuple[float, float, str]]:
    """(시작, 끝, 표시 글). 시간은 발화 글자수 비율로 나눈다."""
    show, spoken = topics.display_values(facts), topics.display_values(facts, spoken=True)
    parts: list[tuple[int, str]] = []
    for s in copy["scenes"]:
        parts += [(len(substitute(c, spoken)), substitute(c, show)) for c in _split(s["narration"])]
    total = sum(n for n, _ in parts)
    out, pos = [], 0.0
    for n, text in parts:
        end = pos + seconds * n / total
        out.append((round(pos, 3), round(end, 3), text))
        pos = end
    return out


def _fit(raw: Path, out: Path, seconds: float) -> float:
    ratio = seconds / config.VOICE_MAX_SEC
    if ratio > config.VOICE_MAX_ATEMPO:
        raise TTSError(f"음성 {seconds:.1f}초 — {config.VOICE_MAX_SEC}초의 {config.VOICE_MAX_ATEMPO}배 초과")
    ratio = max(ratio, config.VOICE_MIN_ATEMPO)
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af", f"atempo={ratio:.5f},apad", "-t", str(config.VIDEO_SEC),
                        "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(out)], capture_output=True, text=True)
    if r.returncode != 0:
        raise TTSError(f"음성 길이 맞춤 실패: {r.stderr[:200]}")
    return min(seconds / ratio, config.VOICE_MAX_SEC)


def narrate(copy: Mapping[str, Any], facts: Mapping[str, Any], backend: Any, out_dir: Path,
            store: Any = None) -> Voice:
    """store 가 있으면 유료 경로(원장 필수), 없으면 더미 백엔드만 허용한다."""
    log.info("[feebiz:tts] v%s 시작 · backend=%s", VERSION, getattr(backend, "name", "?"))
    if store is None and getattr(backend, "name", "") != "dummy":
        raise TTSError("원장 없이 유료 음성을 호출할 수 없음")
    text = spoken_text(copy, facts)
    raw, out = out_dir / "voice.raw.wav", out_dir / "voice.wav"
    fx = float(facts.get("usdkrw") or config.FX_FALLBACK)
    cost_id, krw = None, 0.0
    if store is not None:
        tokens = config.TTS_EST_SECONDS * config.TTS_TOKENS_PER_SEC
        usd = ledger.tts_usd(len(text) + len(config.TTS_STYLE), tokens)
        cost_id = ledger.reserve(store, facts["episode_id"], "tts", config.TTS_MODEL, tokens, usd, fx)
    # 호출이 실패하면 과금 여부를 알 수 없으므로 예약액을 지우지 않는다(상한에 계속 포함)
    res = backend.synthesize(text, config.TTS_VOICE, config.TTS_STYLE, raw)
    if cost_id is not None:
        krw = ledger.settle(store, cost_id, res.output_tokens, ledger.tts_usd(res.input_tokens, res.output_tokens), fx)
    seconds = _fit(raw, out, probe_seconds(raw))
    raw.unlink(missing_ok=True)
    return Voice(out, seconds, krw)
