"""
engines/macro_engine.py
02_macro_liquidity_engine.md 기준 구현.
Raw 시장 데이터 → Standard Signal → Market Score 산출.

v1.10.0 (2026-04-30) — 이슈 G + H 통합 패치
  - 이슈 G: growth_score 가중치 재조정
    · ai_momentum_score 0.15 → 0.07 (단일 섹터 당일 변동률 노이즈 축소)
    · momentum_score 0.20 → 0.28 (SP500/NASDAQ 평균 모멘텀 강화)
  - 이슈 H: risk_score 가중치 재조정 (H-2 채택)
    · vol_term_score 0.25 → 0.15 (VIX 파생 지표 이중계산 해소)
    · vix_score 0.25 → 0.35 (직접 변동성 지표 비중 강화)
  - 이슈 I: 키 충돌 해소 — 본 사이클 보류
    · risk_engine.py compute_market_score() dead code 여부 확인 후 별도 사이클 진행

v1.11.0 (2026-04-30) — F-α-1 시그널 4개 신규 편입
  - inflation_score: cpi_score 신규 편입 (가중치 0.20)
    · CPI YoY 실측치 → infl_exp(시장 기대) 보조
    · oil 0.35→0.30, rate 0.30→0.25, infl_exp 0.35→0.25
  - growth_score: trend_score + labor_score 신규 편입
    · trend(SPY SMA50/200) 0.07, labor(NFP+실업률) 0.10
    · momentum 0.28→0.20, breadth 0.10→0.08, claims 0.10→0.08, nasdaq_rel 0.15→0.10
  - risk_score: pcr_score 신규 편입 (옵션 A U자형 매핑)
    · pcr_risk_map = {1:3, 2:1, 3:3, 4:4} — 양 끝값 모두 위험으로 인식
    · vix 0.35→0.30, sentiment 0.20→0.18, pcr_risk 0.07
"""
VERSION = "1.11.0"

import logging
from typing import Optional
from config.settings import (
    VIX_LOW_THRESHOLD, VIX_HIGH_THRESHOLD,
    US10Y_LOW_THRESHOLD, US10Y_HIGH_THRESHOLD,
    OIL_LOW_THRESHOLD, OIL_HIGH_THRESHOLD,
    DXY_HIGH_THRESHOLD,
    # ── Tier 1 확장 시그널 임계값 (2026-04-01 추가) ──
    FEAR_GREED_FEAR_THRESHOLD, FEAR_GREED_GREED_THRESHOLD,
    BTC_RISK_DROP_THRESHOLD, BTC_RISK_SURGE_THRESHOLD,
    EQUITY_STRONG_MOVE_THRESHOLD, EQUITY_CRASH_THRESHOLD,
    XLF_GLD_RISK_ON_THRESHOLD, XLF_GLD_RISK_OFF_THRESHOLD,
    # ── Tier 2 확장 시그널 임계값 (2026-04-01 추가) ──
    BREADTH_HEALTHY_THRESHOLD, BREADTH_NARROW_THRESHOLD,
    VOL_TERM_BACKWARDATION, VOL_TERM_NORMAL,
    ICSA_LOW_THRESHOLD, ICSA_HIGH_THRESHOLD,
    INFLATION_EXP_LOW, INFLATION_EXP_HIGH,
    EM_STRESS_THRESHOLD,
    # ── Tier 3 확장 시그널 임계값 (2026-04-01 추가) ──
    AI_MOM_STRONG_THRESHOLD, AI_MOM_WEAK_THRESHOLD,
    NASDAQ_REL_GROWTH_THRESHOLD, NASDAQ_REL_VALUE_THRESHOLD,
    BANK_STRESS_THRESHOLD,
    QUADRANT_FLAT_THRESHOLD,
    # ── Priority B 임계값 (2026-04-11 추가) ──────────────────
    CPI_HOT, CPI_ELEVATED, CPI_COOL,
    NFP_STRONG, NFP_MODERATE, NFP_WEAK,
    SECTOR_DEFENSIVE_THR, SECTOR_CYCLICAL_THR,
    COPPER_GOLD_OPTIMISM, COPPER_GOLD_PESSIMISM,
    FED_BS_QE_THR, FED_BS_QT_THR,
    SOFR_STRESS_THR, SOFR_TENSION_THR,
)
from config.settings import (
    # ... 기존 imports 유지 ...
    # ── Priority A 임계값 (2026-04-11 추가) ──────────────────
    GOLD_SAFE_HAVEN_STRONG, GOLD_SAFE_HAVEN_MILD, GOLD_RISK_ON_THRESHOLD,
    SMALL_CAP_RISK_ON_THR, SMALL_CAP_RISK_OFF_THR, SMALL_CAP_RISK_OFF_EXTREME,
    MOVE_CALM, MOVE_ELEVATED, MOVE_STRESSED,
    STAGFLATION_SPY_THR, STAGFLATION_TLT_THR,
    YIELD_SPREAD_NORMAL_BP, YIELD_SPREAD_FLAT_BP, YIELD_SPREAD_DEEP_BP,
    # ── Priority A 고도화 임계값 (v1.9.0 추가) ────────────────
    TLT_RALLY_THR, TLT_STABLE_THR, TLT_WEAK_THR,
    US30Y_HIGH_THR, US30Y_LOW_THR,
    # ── 아이템 4~7 추가 (2026-04-29) ─────────────────────────────
    BEI_HOT, BEI_ELEVATED, BEI_LOW, REAL_RATE_TIGHT,
    IG_SPREAD_LOW, IG_SPREAD_ELEVATED, IG_SPREAD_STRESS,
    SPREAD_2Y30Y_STEEP, SPREAD_2Y30Y_NORMAL, SPREAD_2Y30Y_FLAT,
    MOVE_VIX_DIVERGE_MOVE_THR, MOVE_VIX_DIVERGE_VIX_THR,
    # ── Phase 3 추가 (2026-04-29) ───────────────────────────────
    CNN_FG_GREED, CNN_FG_FEAR,
    CRYPTO_FG_GREED, CRYPTO_FG_FEAR,
    SENTIMENT_DIVERGE_THR,
    FUNDING_LONG_HEAVY_THR, FUNDING_SHORT_HEAVY_THR, FUNDING_NORMAL_RANGE,
    BASIS_LONG_HEAVY_THR, BASIS_SHORT_HEAVY_THR, BASIS_NORMAL_RANGE,
)

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────
# 1. Signal Layer  (출력: 1~5 점수, 낮을수록 Risk-Off 우호)
# ──────────────────────────────────────────────────────────────

def _score_vix(vix: Optional[float]) -> dict:
    """VIX → 변동성 압박 점수 (5=극단 공포, 1=안정)"""
    if vix is None:
        return {"vix_state": "No Data", "volatility_score": 2}
    if vix < 15:
        level, score = "Low", 1
    elif vix < VIX_LOW_THRESHOLD:
        level, score = "Normal", 2
    elif vix < VIX_HIGH_THRESHOLD:
        level, score = "Elevated", 3
    elif vix < 40:
        level, score = "High", 4
    else:
        level, score = "Extreme", 5
    return {"vix_state": level, "volatility_score": score}


def _score_us10y(us10y: Optional[float]) -> dict:
    """US10Y → 금리 환경 점수 (4=고금리 압박)"""
    if us10y is None:
        return {"rate_environment": "No Data", "rate_score": 2}
    if us10y < US10Y_LOW_THRESHOLD:
        env, score = "Low Rate", 1
    elif us10y < US10Y_HIGH_THRESHOLD:
        env, score = "Moderate Rate", 2
    elif us10y < 5.0:
        env, score = "High Rate", 3
    else:
        env, score = "Very High Rate", 4
    return {"rate_environment": env, "rate_score": score}


def _score_oil(oil: Optional[float]) -> dict:
    """WTI → 원자재/인플레이션 압박 점수"""
    if oil is None:
        return {
            "oil_state": "No Data",
            "commodity_pressure_score": 2,
            "oil_shock_signal": False,
        }
    if oil < OIL_LOW_THRESHOLD:
        state, score = "Low", 1
    elif oil < OIL_HIGH_THRESHOLD:
        state, score = "Moderate", 2
    elif oil < 100:
        state, score = "High", 3
    else:
        state, score = "Oil Shock", 4
    return {
        "oil_state": state,
        "commodity_pressure_score": score,
        "oil_shock_signal": score >= 4,
    }


def _score_dxy(dxy: Optional[float]) -> dict:
    """Dollar Index → 유동성 축소 신호"""
    if dxy is None:
        return {
            "dollar_state": "No Data",
            "dollar_tightening_signal": False,
        }
    if dxy < 98:
        state, score = "Weak", 1
    elif dxy < DXY_HIGH_THRESHOLD:
        state, score = "Moderate", 2
    else:
        state, score = "Strong", 3
    return {
        "dollar_state": state,
        "dollar_tightening_signal": score >= 3,
    }


def _score_credit(credit_stress: str) -> dict:
    """신용 스트레스 → 금융 안정 점수"""
    mapping = {"Low": 1, "Moderate": 2, "High": 3, "Unknown": 2}
    score = mapping.get(credit_stress, 2)
    return {
        "credit_stress_signal": credit_stress,
        "financial_stability_score": score,
    }


def _score_yield_curve(inverted: bool) -> dict:
    """장단기 역전 여부 → 경기침체 신호"""
    return {
        "yield_curve_inverted": inverted,
        "recession_signal": inverted,
    }


def _score_news_sentiment(news_sentiment: str) -> dict:
    """뉴스/Reddit 감성 → 심리 점수"""
    mapping = {"Bullish": 1, "Neutral": 2, "Bearish": 3, "Unknown": 2}
    score = mapping.get(news_sentiment, 2)
    return {"sentiment_score": score, "sentiment_state": news_sentiment}


# ──────────────────────────────────────────────────────────────
# 1-B. Tier 1 확장 시그널 (2026-04-01 추가)
#     기존에 수집 중이지만 분석 엔진에 미연결이었던 데이터를
#     시그널로 변환하여 Market Score 정밀도를 높인다.
# ──────────────────────────────────────────────────────────────

def _score_fear_greed(fear_greed: dict) -> dict:
    """
    [T1-1] alternative.me Crypto Fear & Greed Index → 보조 시그널
    ─────────────────────────────────────────────
    ⚠️ 이 함수는 alternative.me crypto F&G만 처리합니다.
       (이전 docstring "CNN/alternative.me" 기재는 잘못됨 — Phase 3에서 정정)

    주식 시장 F&G는 _score_cnn_fg() 사용.
    출력 필드명 fear_greed_*는 후방호환 위해 유지.

    입력: fear_greed dict (collect_fear_greed() 결과)
          - value: 0~100 (0=극도 공포, 100=극도 탐욕)
          - label: "Extreme Fear" / "Fear" / "Neutral" / "Greed" / "Extreme Greed"

    출력: fear_greed_score (1~5, 높을수록 위험/과열)
          - 1: Extreme Fear (역발상 매수 구간)
          - 2: Fear
          - 3: Neutral
          - 4: Greed
          - 5: Extreme Greed (과열 경고)
    """
    if fear_greed is None:
        # 수집 실패 시 중립 반환 — 기존 로직에 영향 없음
        return {"fear_greed_score": 3, "fear_greed_state": "Unknown"}

    value = fear_greed.get("value", 50)

    if value <= 20:
        state, score = "Extreme Fear", 1
    elif value <= FEAR_GREED_FEAR_THRESHOLD:
        state, score = "Fear", 2
    elif value <= FEAR_GREED_GREED_THRESHOLD:
        state, score = "Neutral", 3
    elif value <= 85:
        state, score = "Greed", 4
    else:
        state, score = "Extreme Greed", 5

    return {"fear_greed_score": score, "fear_greed_state": state}


def _score_crypto_risk(crypto: dict) -> dict:
    """
    [T1-2] BTC 24h 등락률 → 위험선호도 보조 시그널
    ─────────────────────────────────────────────────
    목적: BTC는 위험자산 선행지표로 작동하는 경우가 많다.
          BTC 급락 시 전통 자산 리스크오프 전이 가능성,
          BTC 급등 시 과열/투기 심리 경고로 활용한다.

    입력: crypto dict (collect_crypto_prices() 결과)
          - btc_change_pct: 24h 등락률 (%)

    출력: crypto_risk_score (1~4)
          - 1: BTC 안정 (|변화| < 3%)
          - 2: BTC 소폭 변동 (3~5%)
          - 3: BTC 급락 (<-5%) → 리스크오프 전이 경고
          - 4: BTC 급등 (>8%) → 과열/투기 경고
    """
    if not crypto:
        return {"crypto_risk_score": 1, "crypto_risk_state": "Unknown"}

    btc_chg = crypto.get("btc_change_pct", 0.0)

    if btc_chg <= BTC_RISK_DROP_THRESHOLD:
        # BTC 급락 → 위험자산 전반 리스크오프 전이 가능성
        state, score = "BTC Crash", 3
    elif btc_chg >= BTC_RISK_SURGE_THRESHOLD:
        # BTC 급등 → 투기 과열, 변동성 확대 경고
        state, score = "BTC Surge", 4
    elif abs(btc_chg) >= 3.0:
        # BTC 보통 변동
        state, score = "BTC Volatile", 2
    else:
        # BTC 안정
        state, score = "BTC Stable", 1

    return {"crypto_risk_score": score, "crypto_risk_state": state}


def _score_equity_momentum(snapshot: dict) -> dict:
    """
    [T1-3] S&P500 / NASDAQ 일간 등락률 → 모멘텀 시그널
    ──────────────────────────────────────────────────────
    목적: 현재 Growth Score는 VIX + 금리만으로 산출되어
          실제 시장 방향(상승/하락)이 반영되지 않는다.
          S&P500/NASDAQ 등락률을 직접 반영하여 Growth Score를 보강.

    입력: snapshot dict (collect_market_snapshot() 결과)
          - sp500: 일간 등락률 (%)
          - nasdaq: 일간 등락률 (%)

    출력: equity_momentum_score (1~5)
          - 1: 강한 상승 (>1.5%) → 성장 우호
          - 2: 소폭 상승 (0~1.5%)
          - 3: 보합 (-0.5~0%)
          - 4: 소폭 하락 (-2~-0.5%)
          - 5: 급락 (<-2%) → 성장 악화
    """
    sp500_chg = snapshot.get("sp500", 0.0) or 0.0
    nasdaq_chg = snapshot.get("nasdaq", 0.0) or 0.0

    # 두 지수 평균으로 전체 시장 방향 판단
    avg_chg = (sp500_chg + nasdaq_chg) / 2

    if avg_chg >= EQUITY_STRONG_MOVE_THRESHOLD:
        state, score = "Strong Rally", 1
    elif avg_chg >= 0.3:
        state, score = "Mild Rally", 2
    elif avg_chg >= -0.3:
        state, score = "Flat", 3
    elif avg_chg >= EQUITY_CRASH_THRESHOLD:
        state, score = "Mild Decline", 4
    else:
        state, score = "Sharp Decline", 5

    return {
        "equity_momentum_score": score,
        "equity_momentum_state": state,
        "equity_avg_change": round(avg_chg, 2),
    }


def _score_xlf_gld_relative(etf_prices: dict) -> dict:
    """
    [T1-4] XLF(금융) vs GLD(금) 상대강도 → 금융 안정 보조 시그널
    ─────────────────────────────────────────────────────────────
    목적: 현재 Financial Stability Score는 FRED HY스프레드 하나에만
          의존한다. XLF(금융 섹터)와 GLD(금) 상대강도를 추가하면
          시장 참가자의 실시간 안전자산 vs 위험자산 선호를 반영 가능.

    로직: XLF 등락률 - GLD 등락률
          - 양수 → 금융 강세, 위험자산 선호 → 안정
          - 음수 → 금 강세, 안전자산 선호 → 불안정

    입력: etf_prices dict (collect_etf_prices() 결과)
          - XLF: {"price": ..., "change_pct": ...}
          - GLD: {"price": ..., "change_pct": ...}

    출력: xlf_gld_score (1~3)
          - 1: XLF >> GLD → 금융 안정, Risk-On
          - 2: XLF ≈ GLD → 중립
          - 3: GLD >> XLF → 안전자산 선호, 불안정
    """
    if not etf_prices:
        return {"xlf_gld_score": 2, "xlf_gld_state": "Unknown"}

    xlf_data = etf_prices.get("XLF", {})
    gld_data = etf_prices.get("GLD", {})

    xlf_chg = xlf_data.get("change_pct", 0.0) or 0.0
    gld_chg = gld_data.get("change_pct", 0.0) or 0.0

    # XLF - GLD: 양수면 금융 강세, 음수면 금 강세
    spread = xlf_chg - gld_chg

    if spread >= XLF_GLD_RISK_ON_THRESHOLD:
        state, score = "Financial Risk-On", 1
    elif spread <= XLF_GLD_RISK_OFF_THRESHOLD:
        state, score = "Safe Haven Bid", 3
    else:
        state, score = "Neutral", 2

    return {
        "xlf_gld_score": score,
        "xlf_gld_state": state,
        "xlf_gld_spread": round(spread, 2),
    }


def _score_put_call_ratio(pcr_data: dict) -> dict:
    """
    [T1-5] CBOE Put/Call Ratio → 옵션 시장 심리 시그널 (D-2)
    ──────────────────────────────────────────────────────
    PCR > 1.2 → Extreme Bearish (score 4) — 과도한 풋 매수
    PCR > 1.0 → Bearish (score 3) — 풋 우세
    PCR 0.7~1.0 → Neutral (score 2) — 균형
    PCR < 0.7 → Bullish/과열 (score 1) — 과도한 콜 매수
    """
    if not pcr_data or pcr_data.get("pcr", 0) <= 0:
        return {"pcr_score": 2, "pcr_state": "Unknown", "pcr_value": 0.0}

    return {
        "pcr_score": pcr_data.get("pcr_score", 2),
        "pcr_state": pcr_data.get("pcr_state", "Unknown"),
        "pcr_value": pcr_data.get("pcr", 0.0),
    }


# ──────────────────────────────────────────────────────────────
# 1-C. Tier 2 확장 시그널 (2026-04-01 추가)
#     새로운 데이터 소스를 추가 수집하여 분석 엔진에 연결.
#     yfinance: RSP, VIX3M, EEM / FRED: ICSA, T5YIFR
# ──────────────────────────────────────────────────────────────



# ──────────────────────────────────────────────────────────────
# 1-C. Tier 2 확장 시그널 (2026-04-01 추가)
#     새로운 데이터 소스를 추가 수집하여 분석 엔진에 연결.
#     yfinance: RSP, VIX3M, EEM / FRED: ICSA, T5YIFR
# ──────────────────────────────────────────────────────────────

def _score_market_breadth(tier2_data: dict, snapshot: dict) -> dict:
    """
    [T2-1] Market Breadth Signal — RSP/SPY 상대강도
    ─────────────────────────────────────────────────
    목적: S&P500 지수가 상승해도 소수 메가캡(AAPL, NVDA 등)이
          끌고 가는 것인지, 전체 시장이 참여하는 것인지를 구분.
          RSP(균등가중 ETF)와 SPY(시총가중 ETF) 등락률 차이로 판단.

    로직: breadth_spread = RSP등락률 - SPY등락률
          - 양수(RSP > SPY) → 중소형주도 참여, 건강한 랠리
          - 음수(RSP < SPY) → 대형주만 상승, 취약한 랠리
          - SP500 자체가 하락 중이면 breadth 의미 약화 → 보정

    입력: tier2_data (collect_tier2_market_data 결과)
          - rsp_change: RSP 일간 등락률 (%)
          - spy_change: SPY 일간 등락률 (%)

    출력: breadth_score (1~3)
          - 1: 건강한 참여 (Broad Rally)
          - 2: 중립
          - 3: 소수 종목 집중 (Narrow Rally) → Growth 약화 신호
    """
    if not tier2_data:
        return {"breadth_score": 2, "breadth_state": "Unknown", "breadth_spread": 0.0}

    rsp_chg = tier2_data.get("rsp_change")
    spy_chg = tier2_data.get("spy_change")

    # 둘 다 None이면 판단 불가
    if rsp_chg is None or spy_chg is None:
        return {"breadth_score": 2, "breadth_state": "No Data", "breadth_spread": 0.0}

    spread = rsp_chg - spy_chg

    if spread >= BREADTH_HEALTHY_THRESHOLD:
        state, score = "Broad Rally", 1
    elif spread <= BREADTH_NARROW_THRESHOLD:
        state, score = "Narrow Rally", 3
    else:
        state, score = "Neutral", 2

    return {
        "breadth_score": score,
        "breadth_state": state,
        "breadth_spread": round(spread, 2),
    }


def _score_vol_term_structure(snapshot: dict, tier2_data: dict) -> dict:
    """
    [T2-2] Volatility Term Structure Signal — VIX/VIX3M 비율
    ─────────────────────────────────────────────────────────
    목적: 현재 VIX만 사용하면 "공포가 일시적인지 구조적인지" 구분 불가.
          VIX(1개월) vs VIX3M(3개월) 비율을 보면:
            - VIX > VIX3M (백워데이션): 단기 패닉, 시장 급변
            - VIX < VIX3M (컨탱고): 정상 상태, 안정

    로직: ratio = VIX / VIX3M
          - ratio >= 1.0 → 백워데이션 = 구조적 위기 의심
          - ratio < 0.85 → 정상 컨탱고 = 안정
          - 그 사이 → 경계

    입력: snapshot (VIX 가격), tier2_data (VIX3M 가격)

    출력: vol_term_score (1~3)
          - 1: 정상 (컨탱고)
          - 2: 경계
          - 3: 백워데이션 (구조적 위기) → Risk 대폭 가중
    """
    vix = snapshot.get("vix")
    vix3m = tier2_data.get("vix3m") if tier2_data else None

    if vix is None or vix3m is None or vix3m == 0:
        return {"vol_term_score": 2, "vol_term_state": "No Data", "vol_term_ratio": None}

    ratio = vix / vix3m

    if ratio >= VOL_TERM_BACKWARDATION:
        # 백워데이션: 단기 VIX가 장기보다 높음 → 급격한 공포
        state, score = "Backwardation", 3
    elif ratio < VOL_TERM_NORMAL:
        # 정상 컨탱고: 시장 안정
        state, score = "Contango", 1
    else:
        state, score = "Flat", 2

    return {
        "vol_term_score": score,
        "vol_term_state": state,
        "vol_term_ratio": round(ratio, 3),
    }


def _score_initial_claims(fred_data: dict) -> dict:
    """
    [T2-3] Initial Jobless Claims Signal — 실업수당 청구
    ────────────────────────────────────────────────────
    목적: 실물경제 선행지표 중 가장 실시간성이 높은 데이터.
          주간 업데이트되므로 월간 지표(CPI, GDP)보다 빠르게
          노동시장 악화를 감지 가능.

    로직: ICSA (천 명 단위)
          - < 220K → 노동시장 매우 강함 → 성장 우호
          - 220~300K → 정상 범위
          - > 300K → 노동시장 악화 → Recession 경고

    입력: fred_data (collect_macro_data 결과)
          - initial_claims: 천 명 단위 (예: 225.0 = 225,000명)

    출력: claims_score (1~3)
          - 1: 노동시장 강함
          - 2: 정상
          - 3: 노동시장 악화 → Growth 약화 + Recession 가중
    """
    claims = fred_data.get("initial_claims") if fred_data else None

    if claims is None:
        return {"claims_score": 2, "claims_state": "No Data", "claims_value": None}

    if claims < ICSA_LOW_THRESHOLD:
        state, score = "Strong Labor", 1
    elif claims > ICSA_HIGH_THRESHOLD:
        state, score = "Weak Labor", 3
    else:
        state, score = "Normal", 2

    return {
        "claims_score": score,
        "claims_state": state,
        "claims_value": round(claims, 1),
    }


def _score_inflation_expectation(fred_data: dict) -> dict:
    """
    [T2-4] Inflation Expectation Signal — 5Y Breakeven
    ───────────────────────────────────────────────────
    목적: 현재 Inflation Score는 유가 + 금리만 반영.
          시장 참가자의 실제 인플레이션 기대(5년 Breakeven)를
          추가하면 인플레이션 국면 판단이 정밀해짐.

    로직: T5YIFR (%)
          - < 2.0% → 디스인플레이션, 성장 둔화 가능성
          - 2.0~2.8% → Fed 목표 부근, 정상
          - > 2.8% → 인플레이션 우려 → Inflation Score 가중

    입력: fred_data (collect_macro_data 결과)
          - inflation_exp: % (예: 2.35)

    출력: infl_exp_score (1~3)
          - 1: 디스인플레이션 (2% 미만)
          - 2: 정상 (2~2.8%)
          - 3: 인플레이션 우려 (2.8% 초과)
    """
    infl = fred_data.get("inflation_exp") if fred_data else None

    if infl is None:
        return {"infl_exp_score": 2, "infl_exp_state": "No Data", "infl_exp_value": None}

    if infl < INFLATION_EXP_LOW:
        state, score = "Disinflation", 1
    elif infl > INFLATION_EXP_HIGH:
        state, score = "Inflation Concern", 3
    else:
        state, score = "Normal", 2

    return {
        "infl_exp_score": score,
        "infl_exp_state": state,
        "infl_exp_value": round(infl, 2),
    }


def _score_em_stress(tier2_data: dict, snapshot: dict) -> dict:
    """
    [T2-5] Emerging Market Stress Signal — EEM 등락률
    ──────────────────────────────────────────────────
    목적: 신흥국 시장 급락 + 달러 강세가 동시 발생하면
          글로벌 리스크오프가 선진국으로 전이되는 패턴이 반복됨.
          1997 아시아 위기, 2013 Taper Tantrum, 2018 터키 리라 등.

    로직: EEM 등락률
          - EEM < -2% → 신흥국 스트레스
          - EEM < -2% AND DXY 강세 → 위기 전이 위험 (score 상향)
          - EEM 정상 → 글로벌 리스크 안정

    입력: tier2_data (EEM 등락률), snapshot (DXY 가격)

    출력: em_stress_score (1~4)
          - 1: 안정
          - 2: 소폭 약세
          - 3: 스트레스 (EEM 급락)
          - 4: 위기 전이 위험 (EEM 급락 + 달러 강세)
    """
    eem_chg = tier2_data.get("eem_change") if tier2_data else None

    if eem_chg is None:
        return {"em_stress_score": 1, "em_stress_state": "No Data"}

    dxy = snapshot.get("dollar_index", 100.0)
    # DXY 104 이상 = 달러 강세 (settings의 DXY_HIGH_THRESHOLD 참조)
    dollar_strong = dxy is not None and dxy >= 104.0

    if eem_chg <= EM_STRESS_THRESHOLD:
        if dollar_strong:
            # 신흥국 급락 + 달러 강세 동시 → 위기 전이 위험
            state, score = "EM Crisis Spillover", 4
        else:
            state, score = "EM Stress", 3
    elif eem_chg <= -1.0:
        state, score = "EM Mild Weakness", 2
    else:
        state, score = "EM Stable", 1

    return {
        "em_stress_score": score,
        "em_stress_state": state,
    }


# ──────────────────────────────────────────────────────────────
# 1-D. Tier 3 확장 시그널 (2026-04-01 추가)
#     노션 설계서(v2.1)에 정의되었으나 미구현이었던 시그널 보완.
#     ai_momentum / nasdaq_relative / banking_stress
# ──────────────────────────────────────────────────────────────

def _score_ai_momentum(tier2_data: dict) -> dict:
    """
    [T3-1] AI Momentum Signal — SOXX vs QQQ 상대강도
    ─────────────────────────────────────────────────
    목적: 설계서 ai_momentum_signal 구현.
          AI/반도체 섹터가 Tech 전체(QQQ) 대비 강한지 약한지로
          AI 테마 리더십 지속 여부를 판단.
          SOXX가 QQQ보다 강하면 AI 투자 모멘텀 건재,
          약하면 AI 테마 둔화 또는 로테이션 발생.

    로직: spread = SOXX등락률 - QQQ등락률
          - spread > 0.5% → AI 리더십 강함 (Growth 강화)
          - spread < -1.0% → AI 둔화 (Growth 약화 경고)
          - 그 사이 → 중립

    입력: tier2_data (collect_tier2_market_data 결과)
          - soxx_change: SOXX 일간 등락률 (%)
          - qqq_change: QQQ 일간 등락률 (%)

    출력: ai_momentum_score (1~3)
          - 1: AI 리더십 강함 → Growth 보강
          - 2: 중립
          - 3: AI 둔화 → Growth 약화 신호
    """
    if not tier2_data:
        return {"ai_momentum_score": 2, "ai_momentum_state": "No Data", "ai_momentum_spread": 0.0}

    soxx_chg = tier2_data.get("soxx_change")
    qqq_chg = tier2_data.get("qqq_change")

    if soxx_chg is None or qqq_chg is None:
        return {"ai_momentum_score": 2, "ai_momentum_state": "No Data", "ai_momentum_spread": 0.0}

    spread = soxx_chg - qqq_chg

    if spread >= AI_MOM_STRONG_THRESHOLD:
        state, score = "AI Leadership", 1
    elif spread <= AI_MOM_WEAK_THRESHOLD:
        state, score = "AI Slowdown", 3
    else:
        state, score = "Neutral", 2

    return {
        "ai_momentum_score": score,
        "ai_momentum_state": state,
        "ai_momentum_spread": round(spread, 2),
    }


def _score_nasdaq_relative(snapshot: dict) -> dict:
    """
    [T3-2] Nasdaq Relative Signal — NASDAQ vs SP500 상대수익
    ────────────────────────────────────────────────────────
    목적: 설계서 nasdaq_relative_signal 구현.
          NASDAQ이 SP500보다 강하면 Growth/Tech 주도 시장,
          약하면 방어주/가치주 선호(Rotation) 시장.
          Regime 판단의 보조 지표로 활용.

    로직: spread = NASDAQ등락률 - SP500등락률
          - spread > 0.5% → Growth 주도 (Tech Outperform)
          - spread < -0.5% → Value 선호 (Defensive Rotation)
          - 그 사이 → 균형

    입력: snapshot (collect_market_snapshot 결과)
          - nasdaq: NASDAQ 일간 등락률 (%)
          - sp500: SP500 일간 등락률 (%)

    출력: nasdaq_rel_score (1~3)
          - 1: Growth/Tech 주도
          - 2: 균형
          - 3: Value/방어주 선호 → Growth 약화
    """
    sp500_chg = snapshot.get("sp500", 0.0) or 0.0
    nasdaq_chg = snapshot.get("nasdaq", 0.0) or 0.0

    spread = nasdaq_chg - sp500_chg

    if spread >= NASDAQ_REL_GROWTH_THRESHOLD:
        state, score = "Growth Leadership", 1
    elif spread <= NASDAQ_REL_VALUE_THRESHOLD:
        state, score = "Value Rotation", 3
    else:
        state, score = "Balanced", 2

    return {
        "nasdaq_rel_score": score,
        "nasdaq_rel_state": state,
        "nasdaq_rel_spread": round(spread, 2),
    }


def _score_banking_stress(tier2_data: dict, etf_prices: dict) -> dict:
    """
    [T3-3] Banking Stress Signal — KRE vs XLF 상대강도
    ───────────────────────────────────────────────────
    목적: 설계서 banking_stress_signal 구현.
          2023 SVB/시그니처뱅크 사태에서 KRE(지역은행)가
          XLF(금융 전체) 대비 대폭 하락하며 금융 시스템 스트레스를
          선행 감지한 패턴을 자동화.

    로직: spread = KRE등락률 - XLF등락률
          - spread < -1.5% → 지역은행 스트레스 (SVB 패턴)
          - 그 외 → 안정

    입력:
          - tier2_data.kre_change: KRE 일간 등락률 (%)
          - etf_prices.XLF.change_pct: XLF 일간 등락률 (%)

    출력: banking_stress_score (1~3)
          - 1: 안정
          - 2: 소폭 약세
          - 3: 은행 스트레스 → Financial Stability 약화
    """
    kre_chg = tier2_data.get("kre_change") if tier2_data else None

    # XLF는 etf_prices에서 가져옴 (이미 수집 중)
    xlf_chg = None
    if etf_prices:
        xlf_data = etf_prices.get("XLF", {})
        xlf_chg = xlf_data.get("change_pct", 0.0)

    if kre_chg is None or xlf_chg is None:
        return {"banking_stress_score": 1, "banking_stress_state": "No Data", "banking_stress_spread": 0.0}

    spread = kre_chg - xlf_chg

    if spread <= BANK_STRESS_THRESHOLD:
        # KRE가 XLF 대비 대폭 하락 → SVB 패턴, 은행 시스템 스트레스
        state, score = "Bank Stress", 3
    elif spread <= -0.5:
        state, score = "Bank Mild Weakness", 2
    else:
        state, score = "Bank Stable", 1

    return {
        "banking_stress_score": score,
        "banking_stress_state": state,
        "banking_stress_spread": round(spread, 2),
    }

# ══════════════════════════════════════════════════════════════════
# Priority A 확장 시그널 (2026-04-11 추가)
# ══════════════════════════════════════════════════════════════════

def _score_gold(snapshot: dict) -> dict:
    """
    [A-1] Gold Signal — 안전자산 플라이트 감지
    ─────────────────────────────────────────────
    gold 등락률 기준 안전자산 수요 판별.
    VIX 동반 상승 시 "Fear + Safe Haven" 복합 신호로 격상.

    출력: gold_score (1=안전자산강수요 ~ 4=리스크온)
    """
    gold_chg   = snapshot.get("gold_change")
    gold_price = snapshot.get("gold")
    vix        = snapshot.get("vix", 20.0)

    if gold_chg is None:
        return {"gold_score": 2, "gold_state": "No Data", "gold_price": None, "gold_change": None}

    if gold_chg >= GOLD_SAFE_HAVEN_STRONG:
        state, score = "Strong Safe Haven", 1
    elif gold_chg >= GOLD_SAFE_HAVEN_MILD:
        state, score = "Mild Safe Haven", 2
    elif gold_chg <= GOLD_RISK_ON_THRESHOLD:
        state, score = "Risk-ON (Gold Sell)", 4
    else:
        state, score = "Neutral", 3

    # VIX 동반 상승 시 복합 위기 신호 (공포 + 안전자산 플라이트)
    if gold_chg >= GOLD_SAFE_HAVEN_MILD and vix is not None and vix >= 25:
        state = "Fear + Safe Haven"
        score = 1

    return {
        "gold_score":  score,
        "gold_state":  state,
        "gold_price": round(gold_price) if gold_price is not None else None,
        "gold_change": round(gold_chg, 2),
    }


def _score_small_cap_relative(tier2_data: dict, snapshot: dict) -> dict:
    """
    [A-2] Small Cap Relative Strength — IWM vs SPY
    ──────────────────────────────────────────────────
    IWM(소형주) - SPY(대형주) 초과수익률.
    양수 = 리스크ON (소형주 리드), 음수 = 리스크OFF (대형주 도피).

    출력: small_cap_score (1=리스크ON ~ 5=극단 리스크OFF)
    """
    iwm_chg = tier2_data.get("iwm_change") if tier2_data else None
    spy_chg = snapshot.get("sp500") or (tier2_data.get("spy_change") if tier2_data else None)

    if iwm_chg is None or spy_chg is None:
        return {"small_cap_score": 2, "small_cap_state": "No Data",
                "small_cap_gap": None, "iwm_change": iwm_chg}

    gap = round(iwm_chg - spy_chg, 2)

    if gap >= SMALL_CAP_RISK_ON_THR:
        state, score = "Risk-ON Lead", 1
    elif gap >= 0:
        state, score = "Neutral-Positive", 2
    elif gap >= SMALL_CAP_RISK_OFF_THR:
        state, score = "Neutral-Negative", 3
    elif gap >= SMALL_CAP_RISK_OFF_EXTREME:
        state, score = "Risk-OFF", 4
    else:
        state, score = "Risk-OFF Extreme", 5

    return {
        "small_cap_score": score,
        "small_cap_state": state,
        "small_cap_gap":   gap,
        "iwm_change":      round(iwm_chg, 2),
    }


def _score_move(tier2_data: dict, signals: dict = None) -> dict:
    """
    [A-3 고도화] MOVE Index 4단계 + VIX 괴리 복합 시그널 (v1.9.0+)

    4단계 (기존 3단계 → 4단계 확장):
      < 80    → Bond Calm     (1) ← MOVE_CALM
      80~110  → Bond Moderate (2) ← MOVE_CALM ~ MOVE_ELEVATED
      110~140 → Bond Elevated (3) ← MOVE_ELEVATED ~ MOVE_STRESSED
      ≥ 140   → Bond Crisis   (4) ← MOVE_STRESSED+

    VIX 괴리 감지 (신규):
      MOVE ≥ 110 AND VIX ≤ 20 → Bond Leading Stress
      의미: 주식 안심 + 채권 경계 → 채권이 선행하는 리스크 신호
    """
    move = (tier2_data or {}).get("move_index")
    vix  = (signals or {}).get("vix") if signals else None

    if move is None:
        return {
            "move_score": 2, "move_state": "No Data",
            "move_value": None, "move_vix_ratio": None, "move_vix_diverge": False,
        }

    if move < MOVE_CALM:       score, state = 1, "Bond Calm"
    elif move < MOVE_ELEVATED: score, state = 2, "Bond Moderate"
    elif move < MOVE_STRESSED: score, state = 3, "Bond Elevated"
    else:                      score, state = 4, "Bond Crisis"

    move_vix_ratio = None
    if vix and vix > 0:
        move_vix_ratio = round(move / vix, 3)

    diverge = (
        move >= MOVE_VIX_DIVERGE_MOVE_THR and
        vix is not None and
        vix <= MOVE_VIX_DIVERGE_VIX_THR
    )
    if diverge:
        state = "Bond Leading Stress"

    return {
        "move_score":      score,
        "move_state":      state,
        "move_value":      round(move, 1),
        "move_vix_ratio":  move_vix_ratio,
        "move_vix_diverge": diverge,
    }


def _score_spy_tlt_regime(tier2_data: dict, snapshot: dict) -> dict:
    """
    [A-4] SPY/TLT 4상한 시장 국면 판별 — v1.1 3분법 적용
    ──────────────────────────────────────────────────────
    Goldilocks / Reflation / Risk-OFF / Stagflation Fear / Neutral

    v1.0: 0% 이분법 → SPY -0.1%도 Stagflation Fear 판정 (과민)
    v1.1: ±0.3% dead zone 도입 → 노이즈 보합 구간 Neutral 처리

    판정 매트릭스:
      up   + up   → Goldilocks      (1)
      up   + flat → Reflation       (2)
      up   + down → Reflation       (2)
      down + up   → Risk-OFF        (3)
      flat + up   → Risk-OFF Mild   (3)
      flat + flat → Neutral         (2)  ← 핵심: 소폭 변동 구간
      flat + down → Neutral-Weak    (3)
      down + flat → Neutral-Weak    (3)
      down + down → Stagflation Fear (4) ← 실제 위기만
    """
    tlt_chg = tier2_data.get("tlt_change") if tier2_data else None
    spy_chg = snapshot.get("sp500")

    if tlt_chg is None or spy_chg is None:
        return {
            "market_quadrant":       "Unknown",
            "market_quadrant_score": 2,
            "tlt_change":            tlt_chg,
        }

    # 3분법: up / flat / down
    def _dir(chg: float) -> str:
        if chg >= QUADRANT_FLAT_THRESHOLD:
            return "up"
        elif chg <= -QUADRANT_FLAT_THRESHOLD:
            return "down"
        else:
            return "flat"

    spy_dir = _dir(spy_chg)
    tlt_dir = _dir(tlt_chg)

    if spy_dir == "up" and tlt_dir == "up":
        quadrant, score = "Goldilocks", 1
    elif spy_dir == "up":
        quadrant, score = "Reflation", 2
    elif tlt_dir == "up":
        quadrant, score = "Risk-OFF", 3
    elif spy_dir == "flat" and tlt_dir == "flat":
        quadrant, score = "Neutral", 2
    elif spy_dir == "flat" or tlt_dir == "flat":
        quadrant, score = "Neutral-Weak", 3
    else:
        # both down
        quadrant, score = "Stagflation Fear", 4

    return {
        "market_quadrant":       quadrant,
        "market_quadrant_score": score,
        "tlt_change":            round(tlt_chg, 2),
    }

def _score_tlt_health(tier2_data: dict, fred_data: dict) -> dict:
    """
    [A-4 고도화] TLT 4단계 건강도 분석 (v1.9.0)

    tlt_change + us30y 절대값 조합으로 채권 시장 상태를 4단계로 판정합니다.
    기존 _score_spy_tlt_regime() (SPY×TLT 4상한)과 독립적으로 동작합니다.

    판정 기준:
      Rally  : tlt_change ≥ +0.5%  → score=1 (채권 강세, 안전자산 수요)
      Stable : +0.5% > tlt ≥ -0.5% → score=2 (보합)
      Weak   : -0.5% > tlt > -1.5% → score=3 (채권 약세)
      Crash  : tlt_change ≤ -1.5%  → score=4 (채권 급락)

    us30y 레벨 보정 (클리핑: 1~4):
      us30y > 5.0% → score +1 (고금리 = 채권 추가 압박)
      us30y < 3.5% → score -1 (저금리 = 채권 지지)

    Args:
        tier2_data: collect_tier2_market_data() 결과
        fred_data:  collect_macro_data() 결과

    Returns:
        {
            tlt_health_score: int,   # 1(Rally)~4(Crash)
            tlt_health_state: str,   # "TLT Rally|Stable|Weak|Crash|No Data"
            tlt_us30y_level:  str,   # "High|Normal|Low|Unknown"
        }
    """
    tlt_chg = tier2_data.get("tlt_change") if tier2_data else None
    us30y   = fred_data.get("us30y")       if fred_data  else None

    if tlt_chg is None:
        return {
            "tlt_health_score": 2,
            "tlt_health_state": "No Data",
            "tlt_us30y_level":  "Unknown",
        }

    # 기본 4단계 판정
    if tlt_chg >= TLT_RALLY_THR:
        base_score, base_state = 1, "TLT Rally"
    elif tlt_chg > TLT_STABLE_THR:
        base_score, base_state = 2, "TLT Stable"
    elif tlt_chg > TLT_WEAK_THR:
        base_score, base_state = 3, "TLT Weak"
    else:
        base_score, base_state = 4, "TLT Crash"

    # us30y 레벨 보정
    if us30y is not None:
        if us30y > US30Y_HIGH_THR:
            us30y_level    = "High"
            adjusted_score = min(4, base_score + 1)
        elif us30y < US30Y_LOW_THR:
            us30y_level    = "Low"
            adjusted_score = max(1, base_score - 1)
        else:
            us30y_level    = "Normal"
            adjusted_score = base_score
    else:
        us30y_level    = "Unknown"
        adjusted_score = base_score

    state_map = {1: "TLT Rally", 2: "TLT Stable", 3: "TLT Weak", 4: "TLT Crash"}
    return {
        "tlt_health_score": adjusted_score,
        "tlt_health_state": state_map[adjusted_score],
        "tlt_us30y_level":  us30y_level,
    }

# ════════════════════════════════════════════════════════════════════
# Phase 3 신규 시그널 (2026-04-29)
# ════════════════════════════════════════════════════════════════════

def _score_cnn_fg(cnn_fg: dict) -> dict:
    """
    [Phase 3 신규] CNN Stock Market Fear & Greed Index 시그널.

    목적:
      기존 _score_fear_greed()는 alternative.me(crypto)만 처리.
      주식 시장 F&G(CNN)를 별도 시그널로 도입하여 risk_score 정확도 향상.

    출력:
        cnn_fg_value: float | None
        cnn_fg_state: str
        cnn_fg_score: int (1~5) | None  ← None은 fallback 트리거 의미
    """
    if cnn_fg is None or not cnn_fg.get("success"):
        return {
            "cnn_fg_value": None,
            "cnn_fg_state": "Unknown",
            "cnn_fg_score": None,
        }

    value = cnn_fg.get("value")
    if value is None:
        return {
            "cnn_fg_value": None,
            "cnn_fg_state": "Unknown",
            "cnn_fg_score": None,
        }

    if value <= 20:
        state, score = "Extreme Fear", 1
    elif value <= 30:
        state, score = "Fear", 2
    elif value <= 70:
        state, score = "Neutral", 3
    elif value <= 85:
        state, score = "Greed", 4
    else:
        state, score = "Extreme Greed", 5

    return {
        "cnn_fg_value": round(float(value), 1),
        "cnn_fg_state": state,
        "cnn_fg_score": score,
    }

def _score_cnn_fg_zone(cnn_fg_value) -> dict:
    """
    [Phase 3-A 신규] CNN F&G 3구역 분류 시그널 (cross_asset_state와 동일 임계값).
 
    목적:
      cnn_fg_state 5단계 (강도 표현) ↔ cross_asset 4상한 (Greed/Fear 분류)
      두 라벨이 같은 value=64에 다르게 적용되어 콘텐츠 일관성 저하 발생.
      cnn_fg_zone (3구역)을 신설하여 cross_asset과 동일한 임계값 사용.
 
    임계값 (cross_asset과 동일):
      > CNN_FG_GREED (55)   → Greed
      < CNN_FG_FEAR  (45)   → Fear
      그 외                  → Neutral
 
    Args:
        cnn_fg_value: float | None (0~100)
 
    Returns:
        cnn_fg_zone: str (Fear/Neutral/Greed/Unknown)
    """
    if cnn_fg_value is None:
        return {"cnn_fg_zone": "Unknown"}
 
    try:
        v = float(cnn_fg_value)
    except (TypeError, ValueError):
        return {"cnn_fg_zone": "Unknown"}
 
    if v > CNN_FG_GREED:
        return {"cnn_fg_zone": "Greed"}
    if v < CNN_FG_FEAR:
        return {"cnn_fg_zone": "Fear"}
    return {"cnn_fg_zone": "Neutral"}


def _score_cross_asset_sentiment(cnn_fg_value, crypto_fg_value) -> dict:
    """
    [Phase 3 신규] Cross-Asset Sentiment 4상한 분류.

    의미:
      CNN F&G  = 미국 주식 시장 감성
      Crypto F&G (alternative.me) = 크립토 시장 감성
      두 지표는 다른 시장을 측정 → divergence 분석으로 가치 도출

    4상한:
      Risk-On Consensus     주식 Greed + 크립토 Greed
      Risk-Off Consensus    주식 Fear  + 크립토 Fear
      Crypto De-risking     주식 Greed + 크립토 Fear
      Crypto Solo Overheat  주식 Fear  + 크립토 Greed (위험 패턴)
      Mixed                 한쪽 이상 중립
      No Data               데이터 부족
    """
    if cnn_fg_value is None or crypto_fg_value is None:
        return {
            "cross_asset_state": "No Data",
            "cross_asset_score": 2,
            "sentiment_divergence": None,
        }

    try:
        cnn = float(cnn_fg_value)
        crypto = float(crypto_fg_value)
    except (TypeError, ValueError):
        return {
            "cross_asset_state": "No Data",
            "cross_asset_score": 2,
            "sentiment_divergence": None,
        }

    divergence = round(abs(cnn - crypto), 1)

    cnn_greed = cnn > CNN_FG_GREED
    cnn_fear = cnn < CNN_FG_FEAR
    crypto_greed = crypto > CRYPTO_FG_GREED
    crypto_fear = crypto < CRYPTO_FG_FEAR

    if cnn_greed and crypto_greed:
        state, score = "Risk-On Consensus", 3
    elif cnn_fear and crypto_fear:
        state, score = "Risk-Off Consensus", 2
    elif cnn_greed and crypto_fear:
        state, score = "Crypto De-risking", 3
    elif cnn_fear and crypto_greed:
        state, score = "Crypto Solo Overheat", 4
    else:
        state, score = "Mixed", 2

    return {
        "cross_asset_state": state,
        "cross_asset_score": score,
        "sentiment_divergence": divergence,
    }


def _score_btc_funding(funding: dict) -> dict:
    """
    [Phase 3 신규] Binance BTC Funding Rate 시그널.

    판정:
      > +0.05% (8h)  → Long Heavy   (연 54%+)
      < -0.05%       → Short Heavy
      |x| < 0.01%    → Normal
      그 외          → Mild Long / Mild Short
    """
    if funding is None or not funding.get("success"):
        return {
            "btc_funding_rate": None,
            "btc_funding_apr": None,
            "btc_funding_state": "Unknown",
            "btc_funding_score": 2,
        }

    rate = funding.get("funding_rate_8h")
    apr = funding.get("funding_rate_apr")

    if rate is None:
        return {
            "btc_funding_rate": None,
            "btc_funding_apr": None,
            "btc_funding_state": "Unknown",
            "btc_funding_score": 2,
        }

    try:
        rate_f = float(rate)
    except (TypeError, ValueError):
        return {
            "btc_funding_rate": None,
            "btc_funding_apr": None,
            "btc_funding_state": "Unknown",
            "btc_funding_score": 2,
        }

    if rate_f >= FUNDING_LONG_HEAVY_THR:
        state, score = "Long Heavy", 3
    elif rate_f <= FUNDING_SHORT_HEAVY_THR:
        state, score = "Short Heavy", 3
    elif abs(rate_f) < FUNDING_NORMAL_RANGE:
        state, score = "Normal", 1
    elif rate_f > 0:
        state, score = "Mild Long", 2
    else:
        state, score = "Mild Short", 2

    return {
        "btc_funding_rate": round(rate_f, 5),
        "btc_funding_apr": apr,
        "btc_funding_state": state,
        "btc_funding_score": score,
    }


def _score_leverage_overheating(basis_spread, funding_rate) -> dict:
    """
    [Phase 3 신규] Crypto Basis + Binance Funding 결합 BTC 레버리지 과열도.

    판정:
      Long Overheating    Basis > +0.10% AND Funding > +0.05%   (4)
      Short Overheating   Basis < -0.10% AND Funding < -0.05%   (4)
      Mild Long           둘 다 양수 (약함)                        (3)
      Mild Short          둘 다 음수 (약함)                        (3)
      Divergence          부호 다름                                (3)
      Normal              둘 다 정상 범위                          (2)
      No Data             데이터 부족                              (2)
    """
    """
    [Phase 3 / Phase 3-A] Crypto Basis + Funding 결합 BTC 레버리지 과열도.

    Phase 3-A (2026-04-29) 보강:
      - Binance HTTP 451 차단 + OKX/Bybit Failover 모두 실패 시
        funding_rate=None인 상태에서도 basis 단독으로 판정 가능 ("Basis Only" 모드)
    """
    # ── 둘 다 None → No Data ───────────────────────────────────
    if basis_spread is None and funding_rate is None:
        return {
            "leverage_overheating_state": "No Data",
            "leverage_overheating_score": 2,
            "leverage_divergence": False,
        }

    # ── Phase 3-A 신규: Basis Only 모드 ────────────────────────
    # OKX/Bybit 모두 실패해 funding=None인 상태에서도 basis로 판정
    if funding_rate is None and basis_spread is not None:
        try:
            b = float(basis_spread)
        except (TypeError, ValueError):
            return {
                "leverage_overheating_state": "No Data",
                "leverage_overheating_score": 2,
                "leverage_divergence": False,
            }

        if b >= BASIS_LONG_HEAVY_THR:
            return {
                "leverage_overheating_state": "Basis Long Heavy",
                "leverage_overheating_score": 3,
                "leverage_divergence": False,
            }
        if b <= BASIS_SHORT_HEAVY_THR:
            return {
                "leverage_overheating_state": "Basis Short Heavy",
                "leverage_overheating_score": 3,
                "leverage_divergence": False,
            }
        if abs(b) < BASIS_NORMAL_RANGE:
            return {
                "leverage_overheating_state": "Basis Normal",
                "leverage_overheating_score": 2,
                "leverage_divergence": False,
            }
        if b > 0:
            return {
                "leverage_overheating_state": "Basis Mild Long",
                "leverage_overheating_score": 2,
                "leverage_divergence": False,
            }
        return {
            "leverage_overheating_state": "Basis Mild Short",
            "leverage_overheating_score": 2,
            "leverage_divergence": False,
        }

    # ── basis_spread만 None → No Data (basis가 더 신뢰 가능) ────
    if basis_spread is None and funding_rate is not None:
        return {
            "leverage_overheating_state": "No Data",
            "leverage_overheating_score": 2,
            "leverage_divergence": False,
        }

    # ── 둘 다 있음: 기존 4단계 로직 (변경 없음) ────────────────
    try:
        b = float(basis_spread)
        f = float(funding_rate)
    except (TypeError, ValueError):
        return {
            "leverage_overheating_state": "No Data",
            "leverage_overheating_score": 2,
            "leverage_divergence": False,
        }

    # Divergence: 부호 다름
    if b > 0 and f < 0:
        return {
            "leverage_overheating_state": "Divergence (Basis Long, Funding Short)",
            "leverage_overheating_score": 3,
            "leverage_divergence": True,
        }
    if b < 0 and f > 0:
        return {
            "leverage_overheating_state": "Divergence (Basis Short, Funding Long)",
            "leverage_overheating_score": 3,
            "leverage_divergence": True,
        }

    # 강한 롱 과열
    if b >= BASIS_LONG_HEAVY_THR and f >= FUNDING_LONG_HEAVY_THR:
        return {
            "leverage_overheating_state": "Long Overheating",
            "leverage_overheating_score": 4,
            "leverage_divergence": False,
        }

    # 강한 숏 과열
    if b <= BASIS_SHORT_HEAVY_THR and f <= FUNDING_SHORT_HEAVY_THR:
        return {
            "leverage_overheating_state": "Short Overheating",
            "leverage_overheating_score": 4,
            "leverage_divergence": False,
        }

    # 정상 범위
    if abs(b) < BASIS_NORMAL_RANGE and abs(f) < FUNDING_NORMAL_RANGE:
        return {
            "leverage_overheating_state": "Normal",
            "leverage_overheating_score": 2,
            "leverage_divergence": False,
        }

    # 약한 롱
    if b >= 0 and f >= 0:
        return {
            "leverage_overheating_state": "Mild Long",
            "leverage_overheating_score": 3,
            "leverage_divergence": False,
        }

    # 약한 숏
    return {
        "leverage_overheating_state": "Mild Short",
        "leverage_overheating_score": 3,
        "leverage_divergence": False,
    }

def _score_tips_bei(fred_data: dict) -> dict:
    """
    [아이템 4] TIPS Breakeven Inflation 시그널 (v1.9.0+)

    T5YIE(5Y BEI) + T10YIE(10Y BEI) 기반.
    10Y BEI 주 시그널, 없으면 5Y 사용.
    실질금리(us10y - bei_10y) > 2.0% 시 score +1 보정.

    판정:
      > 2.8% → Overheating (4) / 2.3~2.8 → Elevated (3)
      1.8~2.3 → Normal (2) / < 1.8% → Deflationary (1)
    """
    bei_5y  = (fred_data or {}).get("bei_5y")
    bei_10y = (fred_data or {}).get("bei_10y")
    us10y   = (fred_data or {}).get("us10y")

    if bei_10y is None and bei_5y is None:
        return {
            "tips_bei_score": 2, "tips_bei_state": "No Data",
            "tips_bei_5y": None, "tips_bei_10y": None, "real_rate_10y": None,
        }

    primary_bei = bei_10y if bei_10y is not None else bei_5y

    if primary_bei >= BEI_HOT:        base_score, state = 4, "BEI Overheating"
    elif primary_bei >= BEI_ELEVATED: base_score, state = 3, "BEI Elevated"
    elif primary_bei >= BEI_LOW:      base_score, state = 2, "BEI Normal"
    else:                             base_score, state = 1, "BEI Deflationary"

    real_rate = None
    if us10y is not None and bei_10y is not None:
        real_rate = round(us10y - bei_10y, 3)
        if real_rate > REAL_RATE_TIGHT:
            base_score = min(4, base_score + 1)
            state = f"{state} (High Real Rate)"

    return {
        "tips_bei_score": base_score,
        "tips_bei_state": state,
        "tips_bei_5y":    bei_5y,
        "tips_bei_10y":   bei_10y,
        "real_rate_10y":  real_rate,
    }


def _score_ig_spread(fred_data: dict) -> dict:
    """
    [아이템 5] IG Credit Spread 시그널 (v1.9.0+)

    ICE BofA US Corporate Index OAS (BAMLC0A0CM).
    기존 credit_stress(HY 기반) 유지, IG 별도 필드 추가 (Option A).

    판정:
      < 1.0% → Low (1) / 1.0~1.5 → Normal (2)
      1.5~2.5 → Elevated (3) / > 2.5% → Stress (4)
    """
    ig = (fred_data or {}).get("ig_spread")
    hy = (fred_data or {}).get("hy_spread")

    if ig is None:
        return {
            "ig_spread_score": 2, "ig_spread_state": "No Data",
            "ig_spread": None, "ig_hy_gap": None,
        }

    if ig < IG_SPREAD_LOW:        score, state = 1, "IG Low"
    elif ig < IG_SPREAD_ELEVATED: score, state = 2, "IG Normal"
    elif ig < IG_SPREAD_STRESS:   score, state = 3, "IG Elevated"
    else:                          score, state = 4, "IG Stress"

    ig_hy_gap = round(hy - ig, 3) if hy is not None else None

    return {
        "ig_spread_score": score,
        "ig_spread_state": state,
        "ig_spread":       round(ig, 3),
        "ig_hy_gap":       ig_hy_gap,
    }


def _score_yield_curve_long(fred_data: dict) -> dict:
    """
    [아이템 6] 장기 수익률 커브 2Y-30Y 시그널 (v1.9.0+)

    기존 spread_score(2Y-10Y)와 독립 산출.

    판정 (bp):
      > 150 → Long Steep (1) / 50~150 → Long Normal (2)
      0~50  → Long Flat  (3) / < 0   → Long Inverted (4)
    """
    spread_bp = (fred_data or {}).get("spread_2y30y_bp")
    us30y     = (fred_data or {}).get("us30y")

    if spread_bp is None:
        return {
            "spread_2y30y_score": 2, "spread_2y30y_state": "No Data",
            "spread_2y30y_bp": None, "us30y": us30y,
        }

    if spread_bp > SPREAD_2Y30Y_STEEP:    score, state = 1, "Long Steep"
    elif spread_bp > SPREAD_2Y30Y_NORMAL: score, state = 2, "Long Normal"
    elif spread_bp > SPREAD_2Y30Y_FLAT:   score, state = 3, "Long Flat"
    else:                                  score, state = 4, "Long Inverted"

    return {
        "spread_2y30y_score": score,
        "spread_2y30y_state": state,
        "spread_2y30y_bp":    spread_bp,
        "us30y":              us30y,
    }


def _score_yield_spread(fred_data: dict) -> dict:
    """
    [A-5] 2Y-10Y Yield Spread 수치화 (기존 bool → bp 수치 추가)
    ──────────────────────────────────────────────────────────────
    기존 yield_curve_inverted(bool) 유지 + spread_2y10y_bp 수치 추가.
    us2y 직접값도 포함하여 콘텐츠 표시 ("2Y 4.82% / 10Y 4.31%") 가능.

    출력: spread_score (1=정상 ~ 4=심화역전)
    """
    spread_bp = fred_data.get("spread_2y10y_bp") if fred_data else None
    us2y      = fred_data.get("us2y") if fred_data else None

    if spread_bp is None:
        return {
            "spread_score":    2,
            "spread_state":    "No Data",
            "spread_2y10y_bp": None,
            "us2y":            us2y,
        }

    if spread_bp >= YIELD_SPREAD_NORMAL_BP:
        state, score = "Normal Steep", 1
    elif spread_bp >= YIELD_SPREAD_FLAT_BP:
        state, score = "Flat", 2
    elif spread_bp >= YIELD_SPREAD_DEEP_BP:
        state, score = "Inverted", 3
    else:
        state, score = "Deeply Inverted", 4

    return {
        "spread_score":    score,
        "spread_state":    state,
        "spread_2y10y_bp": spread_bp,
        "us2y":            round(us2y, 3) if us2y is not None else None,
    }


def _score_spy_trend(spy_sma_data: dict) -> dict:
    """
    [A-6] SPY SMA50/200 기술적 추세 — 골든크로스/데스크로스 판별
    ──────────────────────────────────────────────────────────────
    SPY 현재가 vs SMA50/200 위치 + 골든/데스크로스 상태 판별.
    200일선 이탈 = 기술적 약세장. 데스크로스 = 중장기 약세 신호.

    출력: trend_score (1=강한상승추세 ~ 4=데스크로스 하락추세)
    """
    if not spy_sma_data:
        return {"trend_score": 2, "trend_state": "No Data",
                "spy_sma50": None, "spy_sma200": None,
                "above_sma200": None, "golden_cross": None}

    price  = spy_sma_data.get("spy_price")
    sma50  = spy_sma_data.get("spy_sma50")
    sma200 = spy_sma_data.get("spy_sma200")

    if not all([price, sma50, sma200]):
        return {"trend_score": 2, "trend_state": "Incomplete Data",
                "spy_sma50": sma50, "spy_sma200": sma200,
                "above_sma200": None, "golden_cross": None}

    above_200    = price > sma200
    above_50     = price > sma50
    golden_cross = sma50 > sma200
    death_cross  = sma50 < sma200
    pct_from_200 = round((price - sma200) / sma200 * 100, 2)

    if above_200 and golden_cross:
        state, score = "Strong Uptrend (Golden Cross)", 1
    elif above_200 and above_50:
        state, score = "Uptrend", 2
    elif above_200 and not above_50:
        state, score = "Uptrend Pullback", 2
    elif not above_200 and above_50:
        state, score = "Bear Recovery", 3
    elif not above_200 and death_cross:
        state, score = "Death Cross Downtrend", 4
    else:
        state, score = "Downtrend", 4

    return {
        "trend_score":     score,
        "trend_state":     state,
        "above_sma200":    above_200,
        "above_sma50":     above_50,
        "golden_cross":    golden_cross,
        "death_cross":     death_cross,
        "spy_sma50":       sma50,
        "spy_sma200":      sma200,
        "pct_from_sma200": pct_from_200,
        "spy_price":       price,
    }


# ──────────────────────────────────────────────────────────────
# 1-D. Priority B 시그널 (2026-04-11 추가)
# ──────────────────────────────────────────────────────────────

def _score_cpi(fred_data: dict) -> dict:
    """
    [B-1] CPI YoY 인플레이션 시그널
    연준 금리 경로의 핵심 지표. 목표치(2%)와의 괴리가 클수록 긴축/완화 압박.
    """
    cpi_yoy      = fred_data.get("cpi_yoy") if fred_data else None
    core_cpi_yoy = fred_data.get("core_cpi_yoy") if fred_data else None

    if cpi_yoy is None:
        return {
            "cpi_score": 2, "cpi_state": "No Data",
            "cpi_yoy": None, "core_cpi_yoy": core_cpi_yoy,
        }

    if cpi_yoy > CPI_HOT:
        state, score = "Hot", 4
    elif cpi_yoy > CPI_ELEVATED:
        state, score = "Elevated", 3
    elif cpi_yoy > CPI_COOL:
        state, score = "Normal", 2
    else:
        state, score = "Cool", 1

    return {
        "cpi_score":     score,
        "cpi_state":     state,
        "cpi_yoy":       cpi_yoy,
        "core_cpi_yoy":  core_cpi_yoy,
    }


def _score_labor_market(fred_data: dict) -> dict:
    """
    [B-2] NFP 비농업고용 + 실업률 복합 노동시장 시그널
    NFP MoM 변화량과 실업률을 결합하여 경기 사이클 판단.
    """
    nfp_change   = fred_data.get("nfp_change") if fred_data else None
    unemployment = fred_data.get("unemployment") if fred_data else None

    if nfp_change is None:
        return {
            "labor_score": 2, "labor_state": "No Data",
            "nfp_change": None, "unemployment": unemployment,
        }

    if nfp_change >= NFP_STRONG:
        state, score = "Strong Labor", 1
    elif nfp_change >= NFP_MODERATE:
        state, score = "Moderate Labor", 2
    elif nfp_change >= NFP_WEAK:
        state, score = "Weak Labor", 3
    else:
        state, score = "Job Loss", 4

    # 실업률 보정: 5% 이상이면 score +1
    if unemployment is not None and unemployment >= 5.0:
        score = min(score + 1, 4)
        state = f"{state} (UR {unemployment:.1f}%)"

    return {
        "labor_score":   score,
        "labor_state":   state,
        "nfp_change":    nfp_change,
        "unemployment":  unemployment,
    }


def _score_sector_rotation(sector_data: dict) -> dict:
    """
    [B-3] 섹터 로테이션 시그널
    방어주(XLV/XLU/XLP) vs 경기민감주(XLI/XLRE/XLB) 상대강도로
    현재 경기 사이클 국면 판단.
    """
    if not sector_data:
        return {"sector_score": 2, "sector_state": "No Data", "sector_spread": None}

    def _avg(*keys):
        vals = [sector_data.get(k) for k in keys if sector_data.get(k) is not None]
        return sum(vals) / len(vals) if vals else None

    defensive = _avg("xlv_change", "xlu_change", "xlp_change")
    cyclical  = _avg("xli_change", "xlre_change", "xlb_change")

    if defensive is None or cyclical is None:
        return {"sector_score": 2, "sector_state": "Incomplete", "sector_spread": None}

    spread = cyclical - defensive  # 양수 = 경기민감 강세

    if spread >= SECTOR_CYCLICAL_THR:
        state, score = "Cyclical Rotation", 1    # 성장 국면
    elif spread <= -SECTOR_DEFENSIVE_THR:
        state, score = "Defensive Rotation", 3   # 방어 국면 (리스크 오프)
    else:
        state, score = "Neutral Rotation", 2

    return {
        "sector_score":    score,
        "sector_state":    state,
        "sector_spread":   round(spread, 2),
        "defensive_avg":   round(defensive, 2),
        "cyclical_avg":    round(cyclical, 2),
    }


def _score_copper_gold(snapshot: dict, sector_data: dict) -> dict:
    """
    [B-4] Copper/Gold Ratio 경기 선행 시그널 (닥터 코퍼)
    구리(산업 수요) vs 금(안전자산) 상대강도로 경기 방향성 선행 판단.
    Gold는 snapshot에서 이미 수집됨 → snapshot 재활용.
    """
    copper_chg = (sector_data or {}).get("copper_change")
    gold_chg   = (snapshot or {}).get("gold_change")

    if copper_chg is None or gold_chg is None:
        return {
            "copper_gold_score": 2, "copper_gold_state": "No Data",
            "copper_gold_spread": None,
        }

    # 구리-금 등락률 차이 (양수 = 구리 강세 = 경기 낙관)
    spread = copper_chg - gold_chg

    if spread >= COPPER_GOLD_OPTIMISM:
        state, score = "Economic Optimism", 1
    elif spread >= 0:
        state, score = "Mild Optimism", 2
    elif spread >= COPPER_GOLD_PESSIMISM:
        state, score = "Mild Concern", 3
    else:
        state, score = "Economic Pessimism", 4

    return {
        "copper_gold_score":  score,
        "copper_gold_state":  state,
        "copper_gold_spread": round(spread, 2),
        "copper_change":      round(copper_chg, 2),
    }


def _score_fed_balance(fred_data: dict) -> dict:
    """
    [B-7] 연준 자산 (QE/QT) 유동성 시그널
    주간 변화량 기준. 확장(QE) = 유동성 공급 = 주가 상방 압력.
    """
    change_bn = (fred_data or {}).get("fed_bs_change_bn")
    total_bn  = (fred_data or {}).get("fed_balance_bn")

    if change_bn is None:
        return {
            "fed_bs_score": 2, "fed_bs_state": "No Data",
            "fed_bs_change_bn": None, "fed_balance_bn": total_bn,
        }

    if change_bn >= FED_BS_QE_THR:
        state, score = "QE Active", 1
    elif change_bn >= 0:
        state, score = "Mild Expansion", 2
    elif change_bn >= FED_BS_QT_THR:
        state, score = "Mild QT", 3
    else:
        state, score = "QT Active", 4

    return {
        "fed_bs_score":    score,
        "fed_bs_state":    state,
        "fed_bs_change_bn": change_bn,
        "fed_balance_bn":  total_bn,
    }


def _score_sofr(fred_data: dict) -> dict:
    """
    [B-8] SOFR 단기 자금시장 시그널
    SOFR과 연방기금금리 차이로 단기 자금 경색 여부 판단.
    """
    sofr      = (fred_data or {}).get("sofr")
    fed_rate  = (fred_data or {}).get("fed_funds_rate")

    if sofr is None:
        return {
            "sofr_score": 2, "sofr_state": "No Data",
            "sofr": None, "sofr_spread": None,
        }

    spread = abs(sofr - fed_rate) if fed_rate is not None else None

    if spread is None:
        state, score = "Unknown", 2
    elif spread >= SOFR_STRESS_THR:
        state, score = "Funding Stress", 4
    elif spread >= SOFR_TENSION_THR:
        state, score = "Mild Tension", 3
    else:
        state, score = "Normal", 2

    return {
        "sofr_score":  score,
        "sofr_state":  state,
        "sofr":        sofr,
        "sofr_spread": round(spread, 3) if spread is not None else None,
    }
    


# ──────────────────────────────────────────────────────────────
# 2. Market Score  (6개 축)
# ──────────────────────────────────────────────────────────────

def compute_market_score(signals: dict) -> dict:
    """
    6개 축 Market Score 산출 — Tier 1+2+3 확장 반영 (2026-04-01)
    ──────────────────────────────────────────────────────────
    출력: 각 축 1~5 (5=위험/부담, 1=안정/우호)

    변경 이력:
      v1.0: VIX + 금리 + Oil + 감성 기반 단순 평균
      v1.1 (Tier 1): Fear&Greed, BTC, 주가모멘텀, XLF/GLD 반영
      v1.2 (Tier 2): Market Breadth, Vol Term, 실업수당, 기대인플레, EM Stress
      v1.3 (Tier 3): AI Momentum, Nasdaq Relative, Banking Stress
           - growth_score: + AI모멘텀 + Nasdaq상대강도
           - financial_stability: + Banking Stress(KRE/XLF)
    """
    # ── 기존 시그널 ──
    vix_score = signals.get("volatility_score", 2)
    rate_score = signals.get("rate_score", 2)
    oil_score = signals.get("commodity_pressure_score", 2)
    stability_score = signals.get("financial_stability_score", 2)
    sentiment_score = signals.get("sentiment_score", 2)

    # ── Tier 1 확장 시그널 ──
    fear_greed_score = signals.get("fear_greed_score", 3)
    crypto_risk_score = signals.get("crypto_risk_score", 1)
    momentum_score = signals.get("equity_momentum_score", 3)
    xlf_gld_score = signals.get("xlf_gld_score", 2)

    # ── Tier 2 확장 시그널 (없으면 중립값 → 기존 로직 보존) ──
    breadth_score = signals.get("breadth_score", 2)        # T2-1: 1~3
    vol_term_score = signals.get("vol_term_score", 2)      # T2-2: 1~3
    claims_score = signals.get("claims_score", 2)          # T2-3: 1~3
    infl_exp_score = signals.get("infl_exp_score", 2)      # T2-4: 1~3
    em_stress_score = signals.get("em_stress_score", 1)    # T2-5: 1~4

    # ── Tier 3 확장 시그널 (없으면 중립값 → 기존 로직 보존) ──
    ai_momentum_score = signals.get("ai_momentum_score", 2)    # T3-1: 1~3
    nasdaq_rel_score = signals.get("nasdaq_rel_score", 2)      # T3-2: 1~3
    banking_stress_score = signals.get("banking_stress_score", 1) # T3-3: 1~3

    # ── F-α-1 신규 편입 시그널 (v1.11.0) ──
    cpi_score = signals.get("cpi_score", 2)            # 1~4: CPI YoY (Cool/Normal/Elevated/Hot)
    labor_score = signals.get("labor_score", 2)        # 1~4: NFP+실업률 (Strong/Moderate/Weak/JobLoss)
    trend_score = signals.get("trend_score", 2)        # 1~4: SPY SMA50/200 (Golden/Up/Bear/Death)
    pcr_score = signals.get("pcr_score", 2)            # 1~4: PCR (Complacency/Neutral/Bearish/ExtremeBearish)

    # PCR 옵션 A (U자형) 매핑 — 양 끝값(과열/공포) 모두 위험으로 인식
    # pcr=1(과도한 콜, Complacency) = 역설적 위험, pcr=4(과도한 풋, 극단공포) = 직접 위험
    pcr_risk_map = {1: 3, 2: 1, 3: 3, 4: 4}
    pcr_risk = pcr_risk_map.get(pcr_score, 2)

    # ═══════════════════════════════════════════════════════
    # growth_score: 성장 환경

    # ═══════════════════════════════════════════════════════
    # growth_score: 성장 환경
    # ═══════════════════════════════════════════════════════
    # v1.2: VIX 20% + 금리 20% + 모멘텀 30% + Breadth 15% + 실업수당 15%
    # v1.3: VIX 15% + 금리 15% + 모멘텀 20% + Breadth 10% + 실업수당 10%
    #       + AI모멘텀 15% + Nasdaq상대 15%
    # v1.10.0 (이슈 G): AI모멘텀 0.15→0.07, 모멘텀 0.20→0.28
    # v1.11.0 (F-α-1): trend_score, labor_score 신규 편입
    #   - trend_score(SPY SMA50/200): 중장기 기술적 추세, 신규 정보 차원
    #   - labor_score(NFP+실업률): 광범위 노동시장, claims(주간) 보조
    #   - momentum 0.28→0.20, breadth 0.10→0.08, claims 0.10→0.08, nasdaq_rel 0.15→0.10
    # 가중치 합 검증: 0.15+0.15+0.20+0.08+0.08+0.07+0.10+0.07+0.10 = 1.00
    growth_raw = (
        vix_score * 0.15 +
        rate_score * 0.15 +
        momentum_score * 0.20 +
        breadth_score * 0.08 +
        claims_score * 0.08 +
        ai_momentum_score * 0.07 +
        nasdaq_rel_score * 0.10 +
        trend_score * 0.07 +
        labor_score * 0.10
    )
    growth_score = max(1, min(5, round(growth_raw)))

    # ═══════════════════════════════════════════════════════
    # inflation_score: 인플레이션 환경
    # ═══════════════════════════════════════════════════════
    # v1.1: (Oil + 금리) / 2
    # v1.2: Oil 35% + 금리 30% + 기대인플레 35%
    # v1.11.0 (F-α-1): cpi_score 신규 편입 (가중치 0.20)
    #   - cpi(실측치): 실현 인플레이션
    #   - infl_exp(시장 기대, 선행) + cpi(실측, 후행) 보완 관계
    #   - oil 0.35→0.30, rate 0.30→0.25, infl_exp 0.35→0.25
    # 가중치 합 검증: 0.30 + 0.25 + 0.25 + 0.20 = 1.00
    inflation_raw = (
        oil_score * 0.30 +
        rate_score * 0.25 +
        infl_exp_score * 0.25 +
        cpi_score * 0.20
    )
    inflation_score = max(1, min(5, round(inflation_raw)))

    # ═══════════════════════════════════════════════════════
    # liquidity_score: 유동성 환경
    # ═══════════════════════════════════════════════════════
    # v1.1: (stability + dollar) / 2
    # v1.2: stability 30% + dollar 30% + EM Stress 40%
    #   - EM Stress: 신흥국 급락+달러강세 → 글로벌 유동성 경색 반영
    dollar_score = 2 if not signals.get("dollar_tightening_signal") else 3
    liquidity_raw = (
        stability_score * 0.30 +
        dollar_score * 0.30 +
        em_stress_score * 0.40
    )
    liquidity_score = max(1, min(5, round(liquidity_raw)))

    # ═══════════════════════════════════════════════════════
    # risk_score: 종합 위험도
    # ═══════════════════════════════════════════════════════
    # v1.1: VIX 30% + 감성 25% + F&G 25% + BTC 20%
    # v1.2: VIX 20% + 감성 15% + F&G 20% + BTC 15% + Vol Term 30%
    #   - Vol Term: 백워데이션이면 구조적 위기 → Risk 대폭 가중
    # ── risk_score 정정 (Phase 3, 2026-04-29) ────────────────────
    # 기존: alternative.me crypto F&G가 주식 risk_score에 20% 잘못 사용
    # 변경: CNN 주식 F&G 사용, crypto F&G 영향 분리
    cnn_fg_score = signals.get("cnn_fg_score")
    fg_risk_map = {1: 4, 2: 3, 3: 2, 4: 3, 5: 4}

    if cnn_fg_score is not None:
        cnn_fg_risk = fg_risk_map.get(cnn_fg_score, 2)
    else:
        # CNN F&G 미수집 → crypto F&G로 임시 대체 (정확도 저하 인지)
        crypto_fg_score = signals.get("fear_greed_score", 3)
        cnn_fg_risk = fg_risk_map.get(crypto_fg_score, 2)
        logger.warning(
            "[MarketScore] CNN F&G 미수집 → crypto F&G로 임시 대체 (정확도 저하)"
        )

    # Phase 3 (2026-04-29): vix 0.25 / sentiment 0.20 / cnn_fg 0.25 / crypto 0.05 / volterm 0.25
    # v1.10.0 (이슈 H, H-2 채택): vol_term 0.25→0.15, vix 0.25→0.35
    # v1.11.0 (F-α-1): pcr_risk 신규 편입 (옵션 A U자형 매핑, 가중치 0.07)
    #   - pcr_risk_map = {1:3, 2:1, 3:3, 4:4} — 양 끝값(과열/공포) 모두 위험 인식
    #   - vix 0.35→0.30, sentiment 0.20→0.18 (미세 조정)
    #   - cnn_fg_risk, crypto_risk, vol_term은 이슈 H 직후라 보존
    # 가중치 합 검증: 0.30 + 0.18 + 0.25 + 0.05 + 0.15 + 0.07 = 1.00
    risk_raw = (
        vix_score * 0.30 +
        sentiment_score * 0.18 +
        cnn_fg_risk * 0.25 +
        crypto_risk_score * 0.05 +
        vol_term_score * 0.15 +
        pcr_risk * 0.07
    )
    risk_score = max(1, min(5, round(risk_raw)))

    # ═══════════════════════════════════════════════════════
    # financial_stability_score: 금융 안정
    # ═══════════════════════════════════════════════════════
    # v1.1: HY 70% + XLF/GLD 30%
    # v1.3: HY 50% + XLF/GLD 20% + Banking Stress 30%
    #   - Banking Stress: KRE/XLF 상대강도 (SVB 패턴 선행 감지)
    stability_raw = (
        stability_score * 0.50 +
        xlf_gld_score * 0.20 +
        banking_stress_score * 0.30
    )
    financial_stability = max(1, min(5, round(stability_raw)))

    score = {
        "growth_score": growth_score,
        "inflation_score": inflation_score,
        "liquidity_score": liquidity_score,
        "risk_score": risk_score,
        "financial_stability_score": financial_stability,
        "commodity_pressure_score": oil_score,
    }
    logger.info(f"[Macro] Market Score: {score} | raw: growth={growth_raw:.4f} risk={risk_raw:.4f}")
    return score


# ──────────────────────────────────────────────────────────────
# 3. 통합 진입점
# ──────────────────────────────────────────────────────────────

def run_macro_engine(
    snapshot: dict,
    fred_data: dict,
    news_sentiment: str,
    fear_greed: dict = None,
    crypto: dict = None,
    etf_prices: dict = None,
    tier2_data: dict = None,
    pcr_data: dict = None,
    spy_sma_data=None,       # ← Priority A
    sector_data: dict = None,     # ← Priority B
    # ── Phase 3 신규 (2026-04-29) ──
    cnn_fg: dict = None,
    btc_funding: dict = None,
    crypto_basis: dict = None,
) -> dict:
    
    """
    시장 스냅샷 + FRED + 뉴스 감성 + 확장 데이터 → 신호 + Market Score 반환.
    ─────────────────────────────────────────────────────────────────────────
    Tier 1 확장 (2026-04-01):
      - fear_greed: Fear & Greed Index → sentiment 보강 (T1-1)
      - crypto: BTC/ETH 가격 → risk appetite 보조 (T1-2)
      - snapshot.sp500/nasdaq: 이미 수집된 등락률 → 모멘텀 (T1-3)
      - etf_prices: XLF/GLD 상대강도 → 금융안정 보강 (T1-4)

    Tier 2 확장 (2026-04-01):
      - tier2_data.rsp/spy: Market Breadth → Growth 참여도 (T2-1)
      - tier2_data.vix3m: Vol Term Structure → Risk 위기구조 (T2-2)
      - fred_data.initial_claims: 실업수당 → Growth 실물경제 (T2-3)
      - fred_data.inflation_exp: 기대인플레 → Inflation 정밀화 (T2-4)
      - tier2_data.eem: EM Stress → Liquidity 글로벌 전이 (T2-5)

    하위호환:
      모든 확장 파라미터가 None이어도 기존 로직 정상 동작.

    Args:
        snapshot: collect_market_snapshot() 결과
        fred_data: collect_macro_data() 결과
        news_sentiment: "Bullish" / "Neutral" / "Bearish"
        fear_greed: collect_fear_greed() 결과 (옵션)
        crypto: collect_crypto_prices() 결과 (옵션)
        etf_prices: collect_etf_prices() 결과 (옵션)
        tier2_data: collect_tier2_market_data() 결과 (옵션)

    Returns:
        macro_result dict (signals + market_score)
    """
    logger.info("[MacroEngine] 분석 시작")

    vix = snapshot.get("vix", 20.0)
    us10y = snapshot.get("us10y", 4.0)
    oil = snapshot.get("oil", 75.0)
    dxy = snapshot.get("dollar_index", 100.0)
    credit_stress = fred_data.get("credit_stress", "Unknown")
    yield_curve_inverted = fred_data.get("yield_curve_inverted", False)

    # ── 기존 7개 시그널 산출 ──
    signals = {}
    signals["vix"] = vix   # Phase 3-B FIX: move_vix_ratio 2차 호출용 raw VIX 보존
    signals.update(_score_vix(vix))
    signals.update(_score_us10y(us10y))
    signals.update(_score_oil(oil))
    signals.update(_score_dxy(dxy))
    signals.update(_score_credit(credit_stress))
    signals.update(_score_yield_curve(yield_curve_inverted))
    signals.update(_score_news_sentiment(news_sentiment))

    # ── Tier 1 확장 5개 시그널 산출 (2026-04-01 + D-2) ──
    signals.update(_score_fear_greed(fear_greed))          # T1-1
    signals.update(_score_crypto_risk(crypto))             # T1-2
    signals.update(_score_equity_momentum(snapshot))        # T1-3
    signals.update(_score_xlf_gld_relative(etf_prices))    # T1-4
    signals.update(_score_put_call_ratio(pcr_data))        # T1-5 (D-2)

    # ── Phase 3 신규 시그널 (2026-04-29) ────────────────────────
    signals.update(_score_cnn_fg(cnn_fg))                  # P3-1: 주식 F&G
    signals.update(_score_btc_funding(btc_funding))        # P3-2: BTC Funding
    # ── Phase 3-A 신규 (2026-04-29): cnn_fg_zone 3구역 ───────
    signals.update(_score_cnn_fg_zone(signals.get("cnn_fg_value")))

    # crypto_fg_* alias (명확화 + 후방호환)
    signals["crypto_fg_value"] = (fear_greed or {}).get("value")
    signals["crypto_fg_state"] = signals.get("fear_greed_state")
    signals["crypto_fg_score"] = signals.get("fear_greed_score")

    # 교차검증 1: cross_asset_sentiment (CNN + crypto F&G)
    signals.update(_score_cross_asset_sentiment(
        cnn_fg_value=signals.get("cnn_fg_value"),
        crypto_fg_value=signals.get("crypto_fg_value"),
    ))                                                      # P3-3

    # 교차검증 2: leverage_overheating (Basis + Funding)
    _basis_for_lev = (crypto_basis or {}).get("basis_spread")
    _funding_for_lev = signals.get("btc_funding_rate")
    signals.update(_score_leverage_overheating(
        basis_spread=_basis_for_lev,
        funding_rate=_funding_for_lev,
    ))                                                      # P3-4

    # ── Tier 2 확장 5개 시그널 산출 (2026-04-01 추가) ──
    # 각 함수는 데이터가 None이어도 안전하게 중립값 반환
    signals.update(_score_market_breadth(tier2_data, snapshot))        # T2-1
    signals.update(_score_vol_term_structure(snapshot, tier2_data))    # T2-2
    signals.update(_score_initial_claims(fred_data))                   # T2-3
    signals.update(_score_inflation_expectation(fred_data))            # T2-4
    signals.update(_score_em_stress(tier2_data, snapshot))             # T2-5

    # ── Tier 3 확장 3개 시그널 산출 (2026-04-01 추가) ──
    # 설계서 v2.1에 정의되었으나 미구현이었던 시그널 보완
    signals.update(_score_ai_momentum(tier2_data))                     # T3-1
    signals.update(_score_nasdaq_relative(snapshot))                   # T3-2
    signals.update(_score_banking_stress(tier2_data, etf_prices))      # T3-3

    # ── Priority A 시그널 (2026-04-11 추가) ──────────────────
    gold_sig        = _score_gold(snapshot)
    small_cap_sig   = _score_small_cap_relative(tier2_data or {}, snapshot)
    move_sig        = _score_move(tier2_data or {}, snapshot)
    tlt_regime_sig  = _score_spy_tlt_regime(tier2_data or {}, snapshot)
    tlt_health_sig      = _score_tlt_health(tier2_data or {}, fred_data or {})
    # ── 아이템 4~7 신규 시그널 (v1.9.0+) ─────────────────────────
    tips_bei_sig        = _score_tips_bei(fred_data or {})
    ig_spread_sig       = _score_ig_spread(fred_data or {})
    yield_curve_long_sig= _score_yield_curve_long(fred_data or {})
    move_sig            = _score_move(tier2_data or {}, signals)   # signals 전달
    yield_spread_sig= _score_yield_spread(fred_data or {})
    spy_trend_sig   = _score_spy_trend(spy_sma_data or {})

    signals.update({
        # A-1: Gold
        "gold_score":            gold_sig["gold_score"],
        "gold_state":            gold_sig["gold_state"],
        "gold_price":            gold_sig.get("gold_price"),
        "gold_change":           gold_sig.get("gold_change"),
        # A-2: Small Cap
        "small_cap_score":       small_cap_sig["small_cap_score"],
        "small_cap_state":       small_cap_sig["small_cap_state"],
        "small_cap_gap":         small_cap_sig.get("small_cap_gap"),
        "iwm_change":            small_cap_sig.get("iwm_change"),
        # A-3: MOVE
        "move_score":            move_sig["move_score"],
        "move_state":            move_sig["move_state"],
        "move_value":            move_sig.get("move_value"),
        "move_vix_ratio":        move_sig.get("move_vix_ratio"),
        # A-4: TLT Regime
        "market_quadrant":       tlt_regime_sig["market_quadrant"],
        "market_quadrant_score": tlt_regime_sig["market_quadrant_score"],
        "tlt_change":            tlt_regime_sig.get("tlt_change"),
        # A-5: Yield Spread
        "spread_score":          yield_spread_sig["spread_score"],
        "spread_state":          yield_spread_sig["spread_state"],
        "spread_2y10y_bp":       yield_spread_sig.get("spread_2y10y_bp"),
        "us2y":                  yield_spread_sig.get("us2y"),
        # A-6: SPY Trend
        "trend_score":           spy_trend_sig["trend_score"],
        "trend_state":           spy_trend_sig["trend_state"],
        "above_sma200":          spy_trend_sig.get("above_sma200"),
        "golden_cross":          spy_trend_sig.get("golden_cross"),
        "death_cross":           spy_trend_sig.get("death_cross"),
        "spy_sma50":             spy_trend_sig.get("spy_sma50"),
        "spy_sma200":            spy_trend_sig.get("spy_sma200"),
        "pct_from_sma200":       spy_trend_sig.get("pct_from_sma200"),
        # A-4 고도화: TLT 건강도 (v1.9.0)
        "tlt_health_score":  tlt_health_sig["tlt_health_score"],
        "tlt_health_state":  tlt_health_sig["tlt_health_state"],
        "tlt_us30y_level":   tlt_health_sig["tlt_us30y_level"],
        # ── 아이템 4: TIPS BEI ───────────────────────────────────
        "tips_bei_score":    tips_bei_sig["tips_bei_score"],
        "tips_bei_state":    tips_bei_sig["tips_bei_state"],
        "tips_bei_5y":       tips_bei_sig["tips_bei_5y"],
        "tips_bei_10y":      tips_bei_sig["tips_bei_10y"],
        "real_rate_10y":     tips_bei_sig["real_rate_10y"],
        # ── 아이템 5: IG Credit Spread ───────────────────────────
        "ig_spread_score":   ig_spread_sig["ig_spread_score"],
        "ig_spread_state":   ig_spread_sig["ig_spread_state"],
        "ig_spread":         ig_spread_sig["ig_spread"],
        "ig_hy_gap":         ig_spread_sig["ig_hy_gap"],
        # ── 아이템 6: US30Y Long Curve ──────────────────────────
        "spread_2y30y_score": yield_curve_long_sig["spread_2y30y_score"],
        "spread_2y30y_state": yield_curve_long_sig["spread_2y30y_state"],
        "spread_2y30y_bp":    yield_curve_long_sig["spread_2y30y_bp"],
        # ── 아이템 7: MOVE VIX 괴리 ─────────────────────────────
        "move_vix_diverge":  move_sig["move_vix_diverge"],
    })

    logger.info(
        f"[MacroEngine] Priority A — "
        f"Gold={gold_sig['gold_state']} | "
        f"SmallCap={small_cap_sig['small_cap_state']}({small_cap_sig.get('small_cap_gap'):+.1f}%p) | "
        f"MOVE={move_sig['move_state']} | "
        f"Quadrant={tlt_regime_sig['market_quadrant']} | "
        f"Spread={yield_spread_sig.get('spread_2y10y_bp')}bp | "
        f"Trend={spy_trend_sig['trend_state']}"
        if small_cap_sig.get('small_cap_gap') is not None else
        f"[MacroEngine] Priority A — Gold={gold_sig['gold_state']} | Trend={spy_trend_sig['trend_state']}"
    )

    # ── Priority B 시그널 (2026-04-11 추가) ──────────────────
    cpi_sig       = _score_cpi(fred_data)
    labor_sig     = _score_labor_market(fred_data)
    sector_sig    = _score_sector_rotation(sector_data or {})
    copper_sig    = _score_copper_gold(snapshot, sector_data or {})
    fed_bs_sig    = _score_fed_balance(fred_data)
    sofr_sig      = _score_sofr(fred_data)

    signals.update({
        # B-1: CPI
        "cpi_score":          cpi_sig["cpi_score"],
        "cpi_state":          cpi_sig["cpi_state"],
        "cpi_yoy":            cpi_sig.get("cpi_yoy"),
        "core_cpi_yoy":       cpi_sig.get("core_cpi_yoy"),
        # B-2: 노동시장
        "labor_score":        labor_sig["labor_score"],
        "labor_state":        labor_sig["labor_state"],
        "nfp_change":         labor_sig.get("nfp_change"),
        "unemployment":       labor_sig.get("unemployment"),
        # B-3: 섹터 로테이션
        "sector_score":       sector_sig["sector_score"],
        "sector_state":       sector_sig["sector_state"],
        "sector_spread":      sector_sig.get("sector_spread"),
        # B-4: Copper/Gold
        "copper_gold_score":  copper_sig["copper_gold_score"],
        "copper_gold_state":  copper_sig["copper_gold_state"],
        "copper_gold_spread": copper_sig.get("copper_gold_spread"),
        # B-7: Fed Balance Sheet
        "fed_bs_score":       fed_bs_sig["fed_bs_score"],
        "fed_bs_state":       fed_bs_sig["fed_bs_state"],
        "fed_bs_change_bn":   fed_bs_sig.get("fed_bs_change_bn"),
        # B-8: SOFR
        "sofr_score":         sofr_sig["sofr_score"],
        "sofr_state":         sofr_sig["sofr_state"],
        "sofr":               sofr_sig.get("sofr"),
        "sofr_spread":        sofr_sig.get("sofr_spread"),
    })

    logger.info(
        f"[MacroEngine] Priority B — "
        f"CPI={cpi_sig['cpi_state']}({cpi_sig.get('cpi_yoy','N/A')}%) | "
        f"Labor={labor_sig['labor_state']} | "
        f"Sector={sector_sig['sector_state']} | "
        f"Cu/Au={copper_sig['copper_gold_state']} | "
        f"FedBS={fed_bs_sig['fed_bs_state']} | "
        f"SOFR={sofr_sig['sofr_state']}"
    )

    # Market Score (Tier 1 + 2 확장 시그널 포함)
    market_score = compute_market_score(signals)

    # ── 로그 출력 ──
    vix_log = f"{vix:.1f}" if vix is not None else "N/A"
    logger.info(
        f"[MacroEngine] VIX={vix_log}({signals['vix_state']}) | "
        f"Rate={signals['rate_environment']} | "
        f"Oil={signals['oil_state']} | "
        f"Dollar={signals['dollar_state']}"
    )
    logger.info(
        f"[MacroEngine] Tier1: F&G={signals.get('fear_greed_state','N/A')} | "
        f"BTC={signals.get('crypto_risk_state','N/A')} | "
        f"Momentum={signals.get('equity_momentum_state','N/A')} | "
        f"XLF/GLD={signals.get('xlf_gld_state','N/A')}"
    )
    logger.info(
        f"[MacroEngine] Tier2: Breadth={signals.get('breadth_state','N/A')} | "
        f"VolTerm={signals.get('vol_term_state','N/A')} | "
        f"Claims={signals.get('claims_state','N/A')} | "
        f"InflExp={signals.get('infl_exp_state','N/A')} | "
        f"EM={signals.get('em_stress_state','N/A')}"
    )
    logger.info(
        f"[MacroEngine] Tier3: AI={signals.get('ai_momentum_state','N/A')} | "
        f"NasRel={signals.get('nasdaq_rel_state','N/A')} | "
        f"Bank={signals.get('banking_stress_state','N/A')}"
    )
    # Phase 3 시그널 로그 (Phase 3-A: zone 추가)
    logger.info(
        f"[MacroEngine] Phase3: CNN_FG={signals.get('cnn_fg_state')}"
        f"(zone={signals.get('cnn_fg_zone')}) | "
        f"CrossAsset={signals.get('cross_asset_state')} | "
        f"BTC_Funding={signals.get('btc_funding_state')} | "
        f"Leverage={signals.get('leverage_overheating_state')}"
    )

    return {
        "signals": signals,
        "market_score": market_score,
    }
