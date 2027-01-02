"""feebiz/render.py — 카드·대화창 그림 (DN2027_0156). AI 이미지 없이 PIL 로만 그린다.

모든 글자는 Canvas.text 를 거친다. 상자에 맞게 줄바꿈·축소하고, 최소 크기에서도 넘치면 RenderError 다.
그려진 글자 영역은 Canvas.texts 에 남아 잘림·겹침 테스트에 쓴다.
색은 국내 관례를 따른다: 오름 빨강, 내림 파랑.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from gen.nuna_weekly.cards import find_font

from . import config, topics
from .validate import substitute

VERSION = "1.1.0"

Box = tuple[int, int, int, int]
WHITE, GRAY, INK = (255, 255, 255), (158, 168, 184), (24, 28, 36)
UP, DOWN, ACCENT = (255, 92, 92), (84, 148, 255), (255, 212, 59)
PANEL, BG_TOP, BG_BOTTOM = (34, 41, 56), (13, 16, 23), (26, 32, 46)
TALK_BG, MINE, THEIRS = (221, 229, 238), (47, 98, 224), (255, 255, 255)
X0, Y0, X1, Y1 = config.SAFE_BOX
HEAD: Box = (X0, 240, X1, 430)
SUB: Box = (X0, 1170, X1, 1330)
FOOT: Box = (X0, 1360, X1, 1490)


class RenderError(RuntimeError):
    """글자가 상자에 들어가지 않거나 화면 규격 위반."""


@lru_cache(maxsize=256)
def _font(px: int, bold: bool) -> ImageFont.FreeTypeFont:
    path, idx = find_font(bold)
    return ImageFont.truetype(path, px, index=idx)


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    rows: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            cand = f"{cur} {word}" if cur else word
            if font.getlength(cand) <= width:
                cur = cand
                continue
            if cur:
                rows.append(cur)
            cur = ""
            for ch in word:                       # 한 단어가 폭보다 길 때만 글자 단위로 나눈다
                if cur and font.getlength(cur + ch) > width:
                    rows.append(cur)
                    cur = ch
                else:
                    cur += ch
        rows.append(cur)
    return rows


def _splits_word(text: str, rows: Sequence[str]) -> bool:
    return " ".join(rows).split() != text.split()


def _balanced(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    """줄 수를 유지하면서 폭을 줄여 마지막 줄에 한 단어만 남는 것을 막는다."""
    best = _wrap(text, font, width)
    for w in range(width - 20, width // 2, -20):
        rows = _wrap(text, font, w)
        if len(rows) != len(best) or _splits_word(text, rows):
            break
        best = rows
    return best


class Canvas:
    def __init__(self, size: tuple[int, int], top: tuple, bottom: tuple) -> None:
        w, h = size
        strip = Image.new("RGB", (1, h))
        strip.putdata([tuple(round(a + (b - a) * y / (h - 1)) for a, b in zip(top, bottom, strict=True))
                       for y in range(h)])
        self.img = strip.resize(size)
        self.d = ImageDraw.Draw(self.img)
        self.texts: list[tuple[str, tuple[float, float, float, float], Box]] = []

    def fit(self, text: str, box: Box, px: int, min_px: int, bold: bool,
            max_lines: int) -> tuple[ImageFont.FreeTypeFont, list[str], int]:
        w, h = box[2] - box[0], box[3] - box[1]
        fallback = None
        for size in range(px, min_px - 1, -2):
            f = _font(size, bold)
            rows, lh = _balanced(text, f, w), round(size * 1.32)
            if len(rows) <= max_lines and lh * len(rows) <= h:
                if not _splits_word(text, rows):
                    return f, rows, lh
                fallback = fallback or (f, rows, lh)
        if fallback:
            return fallback
        raise RenderError(f"글자가 상자에 들어가지 않음: {text[:30]!r} ({w}x{h})")

    def text(self, name: str, text: str, box: Box, px: int, min_px: int = 28, *, bold: bool = True,
             fill: tuple = WHITE, max_lines: int = 3, align: str = "center", valign: str = "middle") -> None:
        f, rows, lh = self.fit(text, box, px, min_px, bold, max_lines)
        total = lh * len(rows)
        y = box[1] if valign == "top" else box[1] + (box[3] - box[1] - total) / 2
        x0s, x1s = [], []
        for row in rows:
            w = f.getlength(row)
            x = box[0] if align == "left" else box[0] + (box[2] - box[0] - w) / 2
            self.d.text((x, y + lh / 2), row, font=f, fill=fill, anchor="lm")
            x0s.append(x)
            x1s.append(x + w)
            y += lh
        self.texts.append((name, (min(x0s), y - total, max(x1s), y), box))

    def panel(self, box: Box, fill: tuple = PANEL, radius: int = 32) -> None:
        self.d.rounded_rectangle(box, radius=radius, fill=fill)


def _tone(v: float) -> tuple:
    r = round(v, 1)
    return UP if r > 0 else DOWN if r < 0 else WHITE


def _bar(c: Canvas, box: Box, v: float, values: Sequence[float], grow: float) -> None:
    """공통 눈금의 막대. 기준선은 값들의 부호에 따라 위·가운데·아래."""
    lo, hi = min(0.0, *values), max(0.0, *values)
    span = (hi - lo) or 1.0
    h = box[3] - box[1]
    zero = box[1] + h * hi / span
    end = zero - h * v / span * grow
    c.d.rectangle((box[0], min(zero, end), box[2], max(zero, end, min(zero, end) + 4)), fill=_tone(v))
    c.d.line((box[0] - 40, zero, box[2] + 40, zero), fill=GRAY, width=3)


def footer_text(facts: Mapping[str, Any]) -> str:
    if facts["topic"] in config.NUMBER_TOPICS:
        return f"{topics.basis_text(facts)}\n출처 {source_text(facts)}\n{config.DISCLAIMER}"
    return config.DISCLAIMER


def source_text(facts: Mapping[str, Any]) -> str:
    if facts["topic"] == "fx_flip":
        return f"{facts['source']}·환율"
    return str(facts.get("source", ""))


def _footer(c: Canvas, facts: Mapping[str, Any], box: Box = FOOT, fill: tuple = GRAY) -> None:
    c.text("footer", footer_text(facts), box, 30, 20, bold=False, fill=fill, max_lines=4)


def _pair(facts: Mapping[str, Any]) -> list[tuple[str, str, float]]:
    """비교 2칸: (이름, 표시값, 값)."""
    v = topics.display_values(facts)
    if facts["topic"] == "fx_flip":
        return [("달러 수익률", v["R_USD"], facts["r_usd"]), ("원화 수익률", v["R_KRW"], facts["r_krw"])]
    return [("단순 3배", v["R_3X"], round(facts["r_base"], 1) * config.LEV_MULTIPLE),
            (f"실제 {facts['symbol']}", v["R_LEV"], facts["r_lev"])]


def _compare(c: Canvas, facts: Mapping[str, Any], top: int, bottom: int, grow: float,
             right: int = X1) -> None:
    pair = _pair(facts)
    half = (right - X0 - 20) // 2
    for i, (name, shown, v) in enumerate(pair):
        x = X0 + i * (half + 20)
        c.panel((x, top, x + half, bottom))
        c.text(f"cmp{i}.name", name, (x + 20, top + 24, x + half - 20, top + 90), 42, 28, fill=GRAY, max_lines=1)
        c.text(f"cmp{i}.value", shown, (x + 16, top + 96, x + half - 16, top + 226), 104, 50, fill=_tone(v),
               max_lines=1)
        _bar(c, (x + half // 2 - 70, top + 270, x + half // 2 + 70, bottom - 40), v, [p[2] for p in pair], grow)


def _rows(c: Canvas, rows: Sequence[tuple[str, str, tuple]], top: int, bottom: int) -> None:
    gap = 20
    h = (bottom - top - gap * (len(rows) - 1)) // len(rows)
    for i, (name, shown, color) in enumerate(rows):
        y = top + i * (h + gap)
        c.panel((X0, y, X1, y + h))
        c.text(f"row{i}.name", name, (X0 + 36, y + 16, X0 + 410, y + h - 16), 42, 26, fill=GRAY, max_lines=2,
               align="left")
        c.text(f"row{i}.value", shown, (X0 + 430, y + 16, X1 - 30, y + h - 16), 84, 44, fill=color, max_lines=1)


def _number_scene(facts: Mapping[str, Any], scene: Mapping[str, Any], grow: float) -> Canvas:
    c = Canvas((config.VIDEO_W, config.VIDEO_H), BG_TOP, BG_BOTTOM)
    v = topics.display_values(facts)
    screen, sid = substitute(scene["screen"], v), scene["id"]
    if sid == "hook":
        c.panel((X0 + 290, 300, X1 - 290, 390), ACCENT, 45)
        c.text("symbol", facts["symbol"], (X0 + 300, 306, X1 - 300, 384), 54, 30, fill=INK, max_lines=1)
        c.text("screen", screen, (X0, 440, X1, 1100), 150, 72, max_lines=6)
    elif sid == "ask":
        c.text("screen", screen, (X0, 280, X1, 720), 110, 56, max_lines=5)
        c.panel((X0, 770, X1, 1130))
        info = f"{v['PERIOD']}\n{facts['asof']} 종가 기준, 배당 미반영\n출처 {source_text(facts)}"
        c.text("info", info, (X0 + 30, 790, X1 - 30, 1110), 46, 30, fill=ACCENT, max_lines=5)
    else:
        c.text("screen", screen, HEAD, 68, 44, max_lines=2)
        if sid == "turn":
            _compare(c, facts, 470, 1130, grow)
        elif sid == "result":
            fx = facts["topic"] == "fx_flip"
            name = "원화 기준 수익률" if fx else "단순 3배와 실제의 차이"
            c.panel((X0, 500, X1, 1100))
            c.text("result.name", name, (X0 + 30, 540, X1 - 30, 640), 52, 34, fill=GRAY, max_lines=1)
            c.text("result.value", v["R_KRW" if fx else "GAP"], (X0 + 30, 660, X1 - 30, 1060), 230, 110,
                   fill=_tone(facts["r_krw"]) if fx else ACCENT, max_lines=1)
        elif facts["topic"] == "fx_flip":
            chg = facts["fx_end"] - facts["fx_start"]
            _rows(c, [(f"시작 환율\n{facts['base_date']}", v["FX_START"], WHITE),
                      (f"기준일 환율\n{facts['asof']}", v["FX_END"], WHITE),
                      ("환율 변화", v["FX_CHG"], _tone(chg))], 470, 1130)
        else:
            base3 = round(facts["r_base"], 1) * config.LEV_MULTIPLE
            _rows(c, [(f"{facts['base_symbol']} 실제", v["R_BASE"], _tone(facts["r_base"])),
                      ("단순 3배 계산", v["R_3X"], _tone(base3)),
                      (f"{facts['symbol']} 실제", v["R_LEV"], _tone(facts["r_lev"]))], 470, 1130)
    return c


def _bubbles(c: Canvas, lines: Sequence[Mapping[str, str]], top: int, bottom: int) -> None:
    """마지막 말풍선이 보이도록 아래쪽부터 들어가는 만큼만 그린다."""
    placed, used = [], 0
    for ln in reversed(lines):
        mine = ln["speaker"] == "나"
        f, rows, lh = c.fit(ln["text"], (0, 0, 600, 260), 58, 46, True, 3)
        w = round(max(f.getlength(r) for r in rows)) + 72
        h = lh * len(rows) + 48
        label = 0 if mine else 52
        if used + h + label + 28 > bottom - top:
            break
        placed.append((ln, mine, w, h, label))
        used += h + label + 28
    y = top
    for i, (ln, mine, w, h, label) in enumerate(reversed(placed)):
        x = X1 - w if mine else X0
        if label:
            c.text(f"bubble{i}.name", ln["speaker"], (X0 + 8, y, X0 + 400, y + 44), 34, 24, bold=False, fill=INK,
                   max_lines=1, align="left")
            y += label
        c.panel((x, y, x + w, y + h), MINE if mine else THEIRS, 36)
        c.text(f"bubble{i}", ln["text"], (x + 30, y + 20, x + w - 30, y + h - 20), 58, 46,
               fill=WHITE if mine else INK, max_lines=3)
        y += h + 28


def _talk_scene(copy: Mapping[str, Any], sid: str, step: int) -> Canvas:
    c = Canvas((config.VIDEO_W, config.VIDEO_H), TALK_BG, TALK_BG)
    lines: list[Mapping[str, str]] = []
    for s in copy["scenes"]:
        if s["id"] == sid:
            if sid == "ask":
                c.text("screen", s["screen"], (X0, 300, X1, 1100), 130, 64, fill=INK, max_lines=6)
                return c
            lines += s["lines"][:step]
            break
        lines += s["lines"]
    partner = next((ln["speaker"] for s in copy["scenes"] for ln in s.get("lines", []) if ln["speaker"] != "나"), "나")
    c.text("partner", partner, (X0, 240, X1, 310), 48, 30, fill=INK, max_lines=1)
    c.d.line((X0, 326, X1, 326), fill=GRAY, width=3)
    _bubbles(c, lines, 360, 1140)
    return c


def scene(facts: Mapping[str, Any], copy: Mapping[str, Any], sid: str, subtitle: str = "", step: int = 9,
          grow: float = 1.0) -> Canvas:
    """영상 한 장면. step = 대화 장면에서 보일 말풍선 수, grow = 막대 길이 비율."""
    talk = facts["topic"] == "ant_talk"
    if talk:
        c = _talk_scene(copy, sid, step)
    else:
        c = _number_scene(facts, next(s for s in copy["scenes"] if s["id"] == sid), grow)
    if subtitle:
        c.text("subtitle", subtitle, SUB, 56, 40, fill=INK if talk else ACCENT, max_lines=2)
    _footer(c, facts, fill=(84, 94, 110) if talk else GRAY)
    return c


def cover(facts: Mapping[str, Any], copy: Mapping[str, Any]) -> Canvas:
    """Instagram 릴스 표지 1080x1920."""
    talk = facts["topic"] == "ant_talk"
    c = Canvas((config.VIDEO_W, config.VIDEO_H), TALK_BG if talk else BG_TOP, TALK_BG if talk else BG_BOTTOM)
    text = substitute(copy["channels"]["instagram"]["cover"], topics.display_values(facts))
    if not talk:
        c.panel((X0 + 240, 380, X1 - 240, 490), ACCENT, 55)
        c.text("symbol", facts["symbol"], (X0 + 250, 386, X1 - 250, 484), 68, 36, fill=INK, max_lines=1)
    c.text("cover", text, (X0, 540, X1, 1220), 190, 72, fill=INK if talk else WHITE, max_lines=5)
    _footer(c, facts, fill=(84, 94, 110) if talk else GRAY)
    return c


def card(facts: Mapping[str, Any], copy: Mapping[str, Any]) -> Canvas:
    """Threads 카드 1080x1350."""
    talk = facts["topic"] == "ant_talk"
    c = Canvas(config.CARD_SIZE, TALK_BG if talk else BG_TOP, TALK_BG if talk else BG_BOTTOM)
    text = substitute(copy["channels"]["threads"]["card"], topics.display_values(facts))
    if talk:
        c.text("card", text, (X0, 120, X1 + 60, 1080), 150, 64, fill=INK, max_lines=7)
    else:
        c.text("card", text, (X0, 90, X1 + 60, 420), 92, 48, max_lines=4)
        _compare(c, facts, 460, 1110, 1.0, X1 + 60)
    _footer(c, facts, (X0, 1160, X1 + 60, 1300), fill=(84, 94, 110) if talk else GRAY)
    return c
