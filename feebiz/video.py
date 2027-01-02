"""feebiz/video.py — 24초 세로 영상 합성 (DN2027_0156). 1080x1920 · 30fps · H.264 yuv420p + AAC."""
from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from . import config, render

VERSION = "1.0.0"
log = logging.getLogger("feebiz.video")

GROW_FRAMES = 18
FADE_FRAMES = 5
PRESET = "veryfast"
FFMPEG_TIMEOUT = 600


class VideoError(RuntimeError):
    """영상 합성·규격 검사 실패."""


def _scene_at(t: float) -> tuple[str, int, int]:
    return next(s for s in config.SCENES if s[1] <= t < s[2])


def _step(lines: int, t: float, start: int, end: int) -> int:
    """대화 장면에서 말풍선을 차례로 보인다."""
    return min(lines, 1 + int((t - start) / (end - start) * lines)) if lines else 9


def frame_keys(copy: Mapping[str, Any], subs: Sequence[tuple[float, float, str]]) -> list[tuple]:
    """프레임별 (장면, 말풍선 수, 자막, 막대 단계)."""
    lines = {s["id"]: len(s.get("lines", [])) for s in copy["scenes"]}
    keys = []
    for i in range(config.VIDEO_SEC * config.VIDEO_FPS):
        t = i / config.VIDEO_FPS
        sid, a, b = _scene_at(t)
        sub = next((x for s, e, x in subs if s <= t < e), "")
        local = i - a * config.VIDEO_FPS
        grow = min(GROW_FRAMES, local + 1) if sid == "turn" and not lines[sid] else GROW_FRAMES
        keys.append((sid, _step(lines[sid], t, a, b), sub, grow))
    return keys


def compose(facts: Mapping[str, Any], copy: Mapping[str, Any], subs: Sequence[tuple[float, float, str]],
            voice: Path, out: Path) -> Path:
    log.info("[feebiz:video] v%s 시작", VERSION)

    @lru_cache(maxsize=8)
    def image(key: tuple) -> Image.Image:
        sid, step, sub, grow = key
        return render.scene(facts, copy, sid, sub, step, grow / GROW_FRAMES).img

    bar = render.ACCENT if facts["topic"] != "ant_talk" else render.MINE
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{config.VIDEO_W}x{config.VIDEO_H}", "-r", str(config.VIDEO_FPS), "-i", "-", "-i", str(voice),
           "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", PRESET, "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-t", str(config.VIDEO_SEC),
           "-movflags", "+faststart", str(out)]
    err_path = out.with_suffix(".ffmpeg.log")
    keys = frame_keys(copy, subs)
    with err_path.open("wb") as err, subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err) as p:
        try:
            prev_scene, fade_from, fade = keys[0][0], None, FADE_FRAMES
            for i, key in enumerate(keys):
                cur = image(key)
                if key[0] != prev_scene:
                    fade_from, fade, prev_scene = image(keys[i - 1]), 0, key[0]
                if fade_from is not None and fade < FADE_FRAMES:
                    fade += 1
                    cur = Image.blend(fade_from, cur, fade / FADE_FRAMES)
                else:
                    cur = cur.copy()
                right = render.X0 + (render.X1 - render.X0) * (i + 1) / len(keys)
                ImageDraw.Draw(cur).rectangle((render.X0, 196, right, 206), fill=bar)
                p.stdin.write(cur.tobytes())
            p.stdin.close()
            p.wait(timeout=FFMPEG_TIMEOUT)
        except BrokenPipeError:
            p.wait(timeout=30)
        except BaseException:
            p.kill()
            raise
    if p.returncode != 0:
        raise VideoError(f"영상 합성 실패: {err_path.read_text(errors='replace')[:300]}")
    err_path.unlink(missing_ok=True)
    check(out)
    return out


def probe(path: Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration,size:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate",
                        "-of", "json", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise VideoError(f"ffprobe 실패: {r.stderr[:200]}")
    raw = json.loads(r.stdout)
    v = next((s for s in raw["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in raw["streams"] if s["codec_type"] == "audio"), {})
    return {"duration": float(raw["format"]["duration"]), "bytes": int(raw["format"]["size"]),
            "video": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
            "pix_fmt": v.get("pix_fmt"), "fps": v.get("r_frame_rate"), "audio": a.get("codec_name")}


def check(path: Path) -> dict[str, Any]:
    p = probe(path)
    want = {"video": "h264", "width": config.VIDEO_W, "height": config.VIDEO_H, "pix_fmt": "yuv420p",
            "fps": f"{config.VIDEO_FPS}/1", "audio": "aac"}
    bad = {k: p[k] for k, v in want.items() if p[k] != v}
    if bad or abs(p["duration"] - config.VIDEO_SEC) > 0.1:
        raise VideoError(f"영상 규격 위반: {bad} duration={p['duration']}")
    return p
