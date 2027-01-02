"""feebiz/topics.py — 회차 일정, 발행 조건, 소재 선별, 표시값 (DN2027_0156). 표준 라이브러리만 사용한다."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from . import config

VERSION = "1.1.0"


class TopicError(ValueError):
    """일정·소재 값 오류."""


# ── 일정 ──────────────────────────────────────────────────────────
def parse_week_start(raw: str) -> date:
    """YYYY-MM-DD 이면서 월요일만 허용한다."""
    try:
        d = date.fromisoformat(raw)
    except (TypeError, ValueError):
        raise TopicError("week_start 는 YYYY-MM-DD 형식이어야 합니다") from None
    if raw != d.isoformat() or d.weekday() != 0:
        raise TopicError(f"week_start 는 화·목·토 발행일이 든 주의 월요일이어야 합니다: {d.isoformat()}")
    return d


def target_week_start(now: datetime) -> date:
    """일요일이면 다음 날(월), 그 외 요일이면 그 주 월요일 (KST)."""
    d = now.astimezone(config.KST).date()
    return d + timedelta(days=1) if d.weekday() == 6 else d - timedelta(days=d.weekday())


def publish_date(week_start: date, topic: str) -> date:
    return week_start + timedelta(days=config.TOPIC_DAY_OFFSET[topic])


def scheduled_for(pub: date) -> datetime:
    return datetime(pub.year, pub.month, pub.day, config.PUBLISH_HOUR_KST, config.PUBLISH_MINUTE_KST,
                    tzinfo=config.KST)


def episode_id(week_start: date, topic: str) -> str:
    return f"feebiz-{publish_date(week_start, topic):%Y%m%d}-{topic}"


def topic_tag(pub: date, topic: str) -> str:
    """Threads 주제 태그 — 회차마다 번갈아 쓴다(같은 소재도 주마다 바뀐다)."""
    week = (pub - date(2027, 1, 4)).days // 7
    n = week * len(config.TOPICS) + config.TOPICS.index(topic)
    return config.THREADS_TOPIC_TAGS[n % len(config.THREADS_TOPIC_TAGS)]


# ── 계산·조건 ─────────────────────────────────────────────────────
def krw_return(r_usd: float, fx_start: float, fx_end: float) -> float:
    """달러 수익률(%)과 환율로 원화 수익률(%)을 계산한다."""
    return ((1 + r_usd / 100) * fx_end / fx_start - 1) * 100


def _sign(v: float) -> int:
    """화면에 보이는 소수 1자리 기준 부호."""
    r = round(v, 1)
    return (r > 0) - (r < 0)


def fx_flip_ok(r_usd: float, r_krw: float) -> bool:
    return _sign(r_usd) * _sign(r_krw) < 0 or round(abs(r_krw - r_usd), 6) >= config.FX_FLIP_MIN_DIFF


def lev_gap_ok(r_lev: float, r_base: float) -> bool:
    simple = r_base * config.LEV_MULTIPLE
    return simple > -100 and round(abs(r_lev - simple), 6) >= config.LEV_GAP_MIN_DIFF


def gap_direction(r_lev: float, r_base: float) -> str:
    """실제 수익률이 단순 3배보다 높으면 above, 낮으면 below, 같으면 equal (화면에 보이는 값 기준)."""
    return {1: "above", -1: "below", 0: "equal"}[_sign(round(r_lev, 1) - round(r_base, 1) * config.LEV_MULTIPLE)]


def condition_ok(facts: Mapping[str, Any]) -> bool:
    if facts["topic"] == "fx_flip":
        return fx_flip_ok(facts["r_usd"], facts["r_krw"])
    if facts["topic"] == "lev_gap":
        return lev_gap_ok(facts["r_lev"], facts["r_base"])
    return True


def still_true(old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[bool, str]:
    """재확인 — 부호가 바뀌었거나 조건 밖이면 (False, 이유)."""
    if old["topic"] == "fx_flip":
        pairs = [("달러 수익률", old["r_usd"], new["r_usd"]), ("원화 수익률", old["r_krw"], new["r_krw"]),
                 ("원화-달러 차이", old["r_krw"] - old["r_usd"], new["r_krw"] - new["r_usd"])]
    elif old["topic"] == "lev_gap":
        m = config.LEV_MULTIPLE
        pairs = [("실제 수익률", old["r_lev"], new["r_lev"]), ("기초 수익률", old["r_base"], new["r_base"]),
                 ("3배와의 차이", old["r_lev"] - m * old["r_base"], new["r_lev"] - m * new["r_base"])]
    else:
        return True, ""
    for name, a, b in pairs:
        if _sign(a) != _sign(b):
            return False, f"{name} 부호 변경 {a:+.1f} → {b:+.1f}"
    if not condition_ok(new):
        return False, "발행 조건 미달"
    return True, ""


def select_fx_flip(cands: Sequence[dict[str, Any]], recent: Iterable[str]) -> dict[str, Any] | None:
    """조건을 만족하는 종목 중 차이가 가장 큰 것. 최근 쓴 종목은 피하고, 모두 최근이면 가장 오래전 것.

    recent 는 최신 사용 순서의 종목 목록이다.
    """
    ok = sorted((c for c in cands if fx_flip_ok(c["r_usd"], c["r_krw"])),
                key=lambda c: (-abs(c["r_krw"] - c["r_usd"]), c["symbol"]))
    order: dict[str, int] = {}
    for i, s in enumerate(recent):
        order.setdefault(s, i)
    fresh = [c for c in ok if c["symbol"] not in order]
    if fresh:
        return fresh[0]
    return max(ok, key=lambda c: order[c["symbol"]]) if ok else None


# ── 표시값(자리표시) ──────────────────────────────────────────────
def _pct(v: float) -> str:
    return f"{round(v, 1) + 0.0:+.1f}%"


def _spoken_pct(v: float) -> str:
    r = round(v, 1)
    return f"{'마이너스 ' if r < 0 else '플러스 ' if r > 0 else ''}{abs(r):.1f}퍼센트"


def basis_text(facts: Mapping[str, Any]) -> str:
    head = "샘플 수치, " if facts.get("sample") else ""
    return f"{head}{facts['period_label']}, {facts['asof']} 종가 기준, 배당 미반영"


def display_values(facts: Mapping[str, Any], spoken: bool = False) -> dict[str, str]:
    """자리표시 → 표시 문자열. 차이는 화면에 보이는 반올림 값끼리 빼서 검산이 맞게 한다."""
    topic = facts["topic"]
    if topic not in config.NUMBER_TOPICS:
        return {}
    pct = _spoken_pct if spoken else _pct
    gap_unit = "퍼센트포인트" if spoken else "%p"
    out = {"SYMBOL": facts["symbol"], "PERIOD": facts["period_label"], "ASOF": facts["asof"],
           "BASIS": basis_text(facts)}
    if topic == "fx_flip":
        gap = abs(round(facts["r_krw"], 1) - round(facts["r_usd"], 1))
        won = (lambda v: f"{v:.0f}원") if spoken else (lambda v: f"{v:,.1f}원")
        out |= {"R_USD": pct(facts["r_usd"]), "R_KRW": pct(facts["r_krw"]), "DIFF": f"{gap:.1f}{gap_unit}",
                "FX_START": won(facts["fx_start"]), "FX_END": won(facts["fx_end"]),
                "FX_CHG": pct((facts["fx_end"] / facts["fx_start"] - 1) * 100)}
    else:
        base = round(facts["r_base"], 1)
        simple = base * config.LEV_MULTIPLE
        out |= {"BASE_SYMBOL": facts["base_symbol"], "R_LEV": pct(facts["r_lev"]), "R_BASE": pct(base),
                "R_3X": pct(simple), "GAP": f"{abs(round(facts['r_lev'], 1) - round(simple, 1)):.1f}{gap_unit}",
                "GAP_DIR": {"above": "높음", "below": "낮음", "equal": "같음"}[gap_direction(facts["r_lev"], base)]}
    return out


def required_numbers(topic: str) -> tuple[str, ...]:
    """대본(음성)과 화면에 모두 나와야 하는 수치."""
    return {"fx_flip": ("R_USD", "R_KRW"), "lev_gap": ("R_LEV", "R_3X")}.get(topic, ())


def longest_facts(topic: str) -> dict[str, Any]:
    """자리표시가 가장 길어지는 가상 사실 — 길이·배치 검사 전용."""
    base = {"topic": topic, "symbol": "GOOGL", "period_label": "2026년 연초 대비", "period_kind": "ytd", "asof": "2026-12-24",
            "base_date": "2025-12-31", "source": config.SOURCE_TEXT, "usdkrw": 1439.0, "sample": False}
    if topic == "fx_flip":
        return base | {"r_usd": -188.8, "r_krw": -199.9, "fx_start": 1888.8, "fx_end": 1488.8}
    if topic == "lev_gap":
        return base | {"base_symbol": "SOXX", "r_lev": -588.8, "r_base": -188.8}
    return base
