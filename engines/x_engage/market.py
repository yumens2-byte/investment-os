"""정규장 세션 결과 수집 — 날짜가 맞는 일봉만 쓴다(추측값 금지).

yfinance 일봉의 마지막 날짜가 대상 세션 날짜와 다르면(휴장·지연·데이터 미반영) None.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Callable

logger = logging.getLogger(__name__)

SP500 = "^GSPC"
NASDAQ = "^IXIC"

# (날짜, 종가) 목록을 돌려주는 함수 — 테스트에서 주입
Fetcher = Callable[[str], list[tuple[date, float]]]


def _yf_closes(symbol: str) -> list[tuple[date, float]]:
    import yfinance as yf

    hist = yf.Ticker(symbol).history(period="10d", interval="1d", auto_adjust=False)
    out: list[tuple[date, float]] = []
    for ts, row in hist.iterrows():
        close = row.get("Close")
        if close is None or close != close:  # NaN
            continue
        out.append((ts.date(), float(close)))
    return out


def session_change_pct(symbol: str, session: date, fetch: Fetcher = _yf_closes) -> float | None:
    """session 날짜 종가의 전일 대비 등락률(%). 날짜 불일치·수집 실패면 None."""
    try:
        closes = sorted(fetch(symbol))
    except Exception as e:  # 네트워크·라이브러리 오류
        logger.warning(f"[XEngage] {symbol} 수집 실패: {e}")
        return None
    if len(closes) < 2:
        return None
    last_d, last_c = closes[-1]
    if last_d != session:
        logger.info(f"[XEngage] {symbol} 마지막 일봉 {last_d} ≠ 대상 세션 {session} → 결과 보류")
        return None
    prev_c = closes[-2][1]
    if prev_c == 0:
        return None
    return round((last_c - prev_c) / prev_c * 100, 4)
