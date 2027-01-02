"""feebiz/facts.py — Yahoo 종가·환율 수집과 수익률 계산 (DN2027_0156).

수집 방식(URL·헤더·응답 해석)은 gen/nuna_weekly/collect.py 와 같은 Yahoo v8 chart 를 쓴다.
주가와 환율은 같은 날짜의 값만 쓴다. 날짜가 비었거나 오래됐으면 FactsError 로 중단한다(추정값 대체 없음).
종가는 분할만 반영되고 배당은 반영되지 않는다 — 문구의 {BASIS} 에 적는다.
"""
from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config.us_market_holidays import is_us_market_holiday

from gen.nuna_weekly.collect import YAHOO_CHART_URL, YAHOO_HEADERS

from . import config, topics

VERSION = "1.1.0"
log = logging.getLogger("feebiz.facts")

YAHOO_PARAMS = {"interval": "1d", "range": "2y"}
HTTP_TIMEOUT = 15
ATTEMPTS = 3
US_CLOSE_BUFFER = (16, 30)             # NY 16:30 이전이면 그날 봉은 미확정으로 본다
Bars = dict[date, float]


class FactsError(RuntimeError):
    """시세 누락·지연 — 유료 단계로 넘어가지 않는다."""


def parse_chart(symbol: str, body: Any) -> Bars:
    try:
        res = body["chart"]["result"][0]
        stamps, closes = res["timestamp"], res["indicators"]["quote"][0]["close"]
        tz = ZoneInfo(res["meta"]["exchangeTimezoneName"])
        out: Bars = {}
        for ts, c in zip(stamps, closes, strict=True):
            if c is None:
                continue
            v = float(c)
            if not math.isfinite(v) or v <= 0:
                raise ValueError
            out[datetime.fromtimestamp(int(ts), tz).date()] = v
    except Exception:
        raise FactsError(f"Yahoo 응답 형식 오류: {symbol}") from None
    if not out:
        raise FactsError(f"Yahoo 종가 없음: {symbol}")
    return out


class YahooClient:
    def __init__(self, session: Any = None, sleep: Callable[[float], None] = time.sleep) -> None:
        if session is None:
            import requests

            session = requests.Session()
        self.s, self._sleep = session, sleep
        self._cache: dict[str, Bars] = {}

    def bars(self, symbol: str) -> Bars:
        if symbol not in self._cache:
            self._cache[symbol] = self._fetch(symbol)
        return self._cache[symbol]

    def _fetch(self, symbol: str) -> Bars:
        last = ""
        for i in range(ATTEMPTS):
            if i:
                self._sleep(2.0 * i)
            try:
                r = self.s.get(YAHOO_CHART_URL.format(symbol=symbol), params=YAHOO_PARAMS, headers=YAHOO_HEADERS,
                               timeout=HTTP_TIMEOUT)
                if r.status_code == 200:
                    return parse_chart(symbol, r.json())
                last = f"HTTP {r.status_code}"
            except FactsError:
                raise
            except Exception as e:
                last = type(e).__name__
            log.warning("Yahoo 호출 실패 %s %d/%d: %s", symbol, i + 1, ATTEMPTS, last)
        raise FactsError(f"Yahoo 수집 실패: {symbol} {last}")


def last_closed_day(now: datetime) -> date:
    """장 마감이 지난 가장 최근 뉴욕 날짜(휴장·주말 포함)."""
    ny = now.astimezone(config.NY)
    return ny.date() if (ny.hour, ny.minute) >= US_CLOSE_BUFFER else ny.date() - timedelta(days=1)


def completed(bars: Bars, now: datetime) -> Bars:
    """장이 끝나지 않은 날의 봉을 뺀다."""
    last = last_closed_day(now)
    return {d: v for d, v in bars.items() if d <= last}


def sessions_between(after: date, last: date) -> list[date]:
    """after 다음 날부터 last 까지의 미국 거래일(주말·휴장 제외)."""
    days = (after + timedelta(days=i) for i in range(1, (last - after).days + 1))
    return [d for d in days if d.weekday() < 5 and not is_us_market_holiday(d)[0]]


def pick_asof(stock: Bars, fx: Bars, now: datetime) -> date:
    """주가와 환율이 모두 있는 가장 최근 날짜. 오래됐으면 중단."""
    common = set(completed(stock, now)) & set(completed(fx, now))
    if not common:
        raise FactsError("주가와 환율이 함께 있는 날짜가 없음")
    asof = max(common)
    age = (now.astimezone(config.KST).date() - asof).days
    if age > config.MAX_STALE_DAYS:
        raise FactsError(f"기준일이 오래됨: {asof} ({age}일 전, 허용 {config.MAX_STALE_DAYS}일)")
    return asof


def pick_period(stock: Bars, asof: date) -> tuple[str, str, date]:
    """(종류, 표시 이름, 시작 기준일). 연초 거래일이 적으면 최근 1년."""
    ytd = [d for d in stock if d.year == asof.year and d <= asof]
    if len(ytd) >= config.MIN_YTD_SESSIONS:
        kind, label, goal = "ytd", f"{asof.year}년 연초 대비", date(asof.year - 1, 12, 31)
    else:
        kind, label = "1y", "최근 1년"
        goal = asof.replace(year=asof.year - 1, day=min(asof.day, 28) if asof.month == 2 else asof.day)
    base = max((d for d in stock if d <= goal), default=None)
    if base is None or (goal - base).days > config.BASE_MAX_GAP_DAYS:
        raise FactsError(f"{label} 시작 종가 없음(목표일 {goal})")
    return kind, label, base


def _at(bars: Bars, d: date, name: str) -> float:
    if d not in bars:
        raise FactsError(f"{name} {d} 값 없음")
    return bars[d]


def _fx_at(fx: Bars, d: date) -> float:
    v = _at(fx, d, "환율")
    lo, hi = config.FX_SANE_RANGE
    if not lo <= v <= hi:
        raise FactsError(f"환율 이상값: {v}")
    return v


def _ret(start: float, end: float) -> float:
    return (end / start - 1) * 100


def _common(topic: str, symbol: str, label: str, kind: str, base: date, asof: date, usdkrw: float) -> dict[str, Any]:
    return {"schema": 1, "topic": topic, "symbol": symbol, "period_kind": kind, "period_label": label,
            "base_date": base.isoformat(), "asof": asof.isoformat(), "usdkrw": round(usdkrw, 4),
            "source": config.SOURCE_TEXT, "dividend_included": False, "sample": False}


def fx_flip_facts(symbol: str, stock: Bars, fx: Bars, asof: date,
                  period: tuple[str, str, date]) -> dict[str, Any]:
    kind, label, base = period
    fx0, fx1 = _fx_at(fx, base), _fx_at(fx, asof)
    r_usd = _ret(_at(stock, base, symbol), _at(stock, asof, symbol))
    return _common("fx_flip", symbol, label, kind, base, asof, fx1) | {
        "r_usd": round(r_usd, 6), "r_krw": round(topics.krw_return(r_usd, fx0, fx1), 6),
        "fx_start": round(fx0, 4), "fx_end": round(fx1, 4)}


def lev_gap_facts(lev: Bars, base_bars: Bars, asof: date, period: tuple[str, str, date],
                  usdkrw: float) -> dict[str, Any]:
    kind, label, base = period
    s, b = config.LEV_SYMBOL, config.LEV_BASE_SYMBOL
    out = _common("lev_gap", s, label, kind, base, asof, usdkrw) | {
        "base_symbol": b, "r_lev": round(_ret(_at(lev, base, s), _at(lev, asof, s)), 6),
        "r_base": round(_ret(_at(base_bars, base, b), _at(base_bars, asof, b)), 6)}
    return out | {"gap_direction": topics.gap_direction(out["r_lev"], out["r_base"])}


def compute(topic: str, client: YahooClient, now: datetime, recent: Iterable[str] = ()) -> dict[str, Any]:
    """소재별 사실. 조건 미달이면 facts 에 'skip_reason' 이 들어간다."""
    if topic == "ant_talk":
        return {"schema": 1, "topic": topic, "sample": False}
    fx = client.bars(config.FX_SYMBOL)
    if topic == "lev_gap":
        lev, base = client.bars(config.LEV_SYMBOL), client.bars(config.LEV_BASE_SYMBOL)
        both = {d: v for d, v in lev.items() if d in base}
        asof = pick_asof(both, fx, now)
        facts = lev_gap_facts(lev, base, asof, pick_period(both, asof), _fx_at(fx, asof))
        if not topics.condition_ok(facts):
            facts["skip_reason"] = f"차이 {config.LEV_GAP_MIN_DIFF}%p 미만이거나 단순 3배가 -100% 이하"
        return facts
    cands, errors = [], []
    for sym in config.CANDIDATES:
        try:
            stock = client.bars(sym)
            asof = pick_asof(stock, fx, now)
            cands.append(fx_flip_facts(sym, stock, fx, asof, pick_period(stock, asof)))
        except FactsError as e:
            errors.append(f"{sym}: {e}")
            log.warning("후보 제외 %s", errors[-1])
    if not cands:
        raise FactsError("계산 가능한 종목 없음 — " + " / ".join(errors[:3]))
    newest = max(c["asof"] for c in cands)
    cands = [c for c in cands if c["asof"] == newest]
    best = topics.select_fx_flip(cands, recent)
    if best is None:
        top = max(cands, key=lambda c: abs(c["r_krw"] - c["r_usd"]))
        return top | {"skip_reason": f"부호 반전 없음, 차이 {config.FX_FLIP_MIN_DIFF}%p 미만"}
    return best


def _check_basis(old: Mapping[str, Any], asof: date, now: datetime) -> None:
    """새 기준일이 저장된 기준일과 같으면, 그사이 미국 거래일이 있었는지로 휴장과 시세 누락을 구분한다."""
    before = date.fromisoformat(old["asof"])
    if asof < before:
        raise FactsError(f"최신 기준일 {asof} 이 저장된 기준일 {before} 이전")
    if asof > before:
        return
    missed = sessions_between(asof, last_closed_day(now))
    if missed:
        raise FactsError(f"거래일 {missed[-1]} 의 주가 또는 환율이 아직 없음 — 기준일 {asof}")
    log.warning("새 거래일 없음(휴장·주말) — 기준일 %s 유지", asof)


def recompute(old: Mapping[str, Any], client: YahooClient, now: datetime) -> dict[str, Any]:
    """재확인용 — 같은 종목·같은 시작일로 최신 종가까지 다시 계산한다."""
    fx = client.bars(config.FX_SYMBOL)
    period = (old["period_kind"], old["period_label"], date.fromisoformat(old["base_date"]))
    if old["topic"] == "fx_flip":
        stock = client.bars(old["symbol"])
        asof = pick_asof(stock, fx, now)
        _check_basis(old, asof, now)
        return fx_flip_facts(old["symbol"], stock, fx, asof, period)
    lev, base = client.bars(config.LEV_SYMBOL), client.bars(config.LEV_BASE_SYMBOL)
    both = {d: v for d, v in lev.items() if d in base}
    asof = pick_asof(both, fx, now)
    _check_basis(old, asof, now)
    return lev_gap_facts(lev, base, asof, period, _fx_at(fx, asof))


def check_fresh(facts: Mapping[str, Any], now: datetime) -> None:
    """유료 단계 직전 재확인 — 저장된 사실이 비었거나 오래됐으면 중단."""
    if facts.get("topic") not in config.NUMBER_TOPICS:
        return
    need = ("asof", "base_date", "period_label", "symbol", *{
        "fx_flip": ("r_usd", "r_krw", "fx_start", "fx_end"), "lev_gap": ("r_lev", "r_base", "base_symbol"),
    }[facts["topic"]])
    missing = [k for k in need if facts.get(k) in (None, "")]
    if missing:
        raise FactsError(f"사실 값 누락: {missing}")
    age = (now.astimezone(config.KST).date() - date.fromisoformat(facts["asof"])).days
    if age > config.MAX_STALE_DAYS:
        raise FactsError(f"기준일이 오래됨: {facts['asof']} ({age}일 전)")


def sample_facts(topic: str, path: Path = config.FIXTURES / "sample_facts.json") -> dict[str, Any]:
    """dry_run 제작용 — 샘플 시세로 같은 계산식을 돌린다. 화면에 '샘플 수치'로 표시된다."""
    if topic == "ant_talk":
        return {"schema": 1, "topic": topic, "sample": True}
    raw = json.loads(path.read_text(encoding="utf-8"))
    d0, d1 = date.fromisoformat(raw["base_date"]), date.fromisoformat(raw["asof"])
    bars = {s: {d0: v[0], d1: v[1]} for s, v in raw["prices"].items()}
    fx = {d0: raw["fx"][0], d1: raw["fx"][1]}
    period = (raw["period_kind"], raw["period_label"], d0)
    out = (fx_flip_facts("SOXL", bars["SOXL"], fx, d1, period) if topic == "fx_flip"
           else lev_gap_facts(bars["SOXL"], bars["SOXX"], d1, period, fx[d1]))
    return out | {"sample": True}
