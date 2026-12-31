"""
tests/test_none_price_guards.py
================================
수집 실패로 스냅샷 값이 None일 때 macro/alert 엔진이 비교 연산 TypeError로
죽지 않는지 검증한다.

배경 (2026-12-31 KST):
  Yahoo v8 chart API가 선물(CL=F/GC=F/HG=F)에 대해 빈 quote({})를 반환 →
  oil/gold/copper가 None으로 수집됨 →
  engines/macro_engine.py `_score_oil`: TypeError ('<' NoneType vs float)
  engines/alert_engine.py `_oil_alert`: TypeError ('<=' NoneType vs int)
  (runs 52800227706, 52830442203, 52882202364)

원칙: 데이터가 없으면 가짜 가격을 넣지 않고 중립 점수("No Data") 또는 알림 생략.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DRY_RUN", "true")
os.environ.setdefault("LOG_LEVEL", "ERROR")
os.environ.setdefault("FRED_API_KEY", "test")
os.environ.setdefault("X_API_KEY", "test")
os.environ.setdefault("X_API_SECRET", "test")
os.environ.setdefault("X_ACCESS_TOKEN", "test")
os.environ.setdefault("X_ACCESS_TOKEN_SECRET", "test")

sys.path.insert(0, str(Path(__file__).parent.parent))

from engines.macro_engine import (
    _score_oil,
    _score_vix,
    _score_us10y,
    _score_dxy,
    run_macro_engine,
)
from engines.alert_engine import (
    _oil_alert,
    _vix_alert,
    _spy_alert,
    _crisis_alert,
    _fed_shock_alert,
    _vix_countdown_alert,
    run_alert_engine,
)


# ── macro_engine: 스코어 함수 ─────────────────────────────────

def test_score_oil_none_returns_neutral_no_data():
    r = _score_oil(None)
    assert r == {
        "oil_state": "No Data",
        "commodity_pressure_score": 2,
        "oil_shock_signal": False,
    }


def test_score_oil_valid_values_unchanged():
    assert _score_oil(60.0)["commodity_pressure_score"] == 1
    assert _score_oil(60.0)["oil_state"] == "Low"
    r = _score_oil(85.0)
    assert (r["commodity_pressure_score"], r["oil_state"]) == (2, "Moderate")
    assert _score_oil(95.0)["commodity_pressure_score"] == 3
    r = _score_oil(105.0)
    assert (r["commodity_pressure_score"], r["oil_state"]) == (4, "Oil Shock")
    assert r["oil_shock_signal"] is True


def test_score_vix_us10y_dxy_none_return_neutral():
    assert _score_vix(None) == {"vix_state": "No Data", "volatility_score": 2}
    assert _score_us10y(None) == {"rate_environment": "No Data", "rate_score": 2}
    assert _score_dxy(None) == {
        "dollar_state": "No Data",
        "dollar_tightening_signal": False,
    }


def test_run_macro_engine_with_observed_none_oil_does_not_crash():
    # 52882202364 / 52800227706 당시 스냅샷 형태: oil/gold/copper만 수집 실패
    snapshot = {
        "sp500": -0.84, "nasdaq": -0.5, "vix": 16.82, "us10y": 4.1,
        "oil": None, "dollar_index": 98.5, "gold": None, "gold_change": None,
    }
    result = run_macro_engine(snapshot, {}, "Neutral")
    signals = result["signals"]
    assert signals["oil_state"] == "No Data"
    assert signals["commodity_pressure_score"] == 2
    assert signals["oil_shock_signal"] is False
    assert signals["vix_state"] == "Normal"  # 정상 수집된 VIX는 그대로 반영


def test_run_macro_engine_all_snapshot_none_does_not_crash():
    snapshot = {
        "sp500": None, "nasdaq": None, "vix": None, "us10y": None,
        "oil": None, "dollar_index": None, "gold": None, "gold_change": None,
    }
    result = run_macro_engine(snapshot, {}, "Neutral")
    assert result["signals"]["oil_state"] == "No Data"
    assert result["signals"]["vix_state"] == "No Data"
    assert result["market_score"]["commodity_pressure_score"] == 2


# ── alert_engine: 개별 감지 함수 ──────────────────────────────

def test_oil_alert_none_or_missing_returns_none():
    assert _oil_alert({"oil": None}, None) is None
    assert _oil_alert({}, None) is None
    assert _oil_alert({"oil": None}, {"oil": 80.0}) is None
    assert _oil_alert({"oil": 80.0}, {"oil": None}) is None
    assert _oil_alert({"oil": 0}, {"oil": 80.0}) is None


def test_oil_alert_valid_values_unchanged():
    sig = _oil_alert({"oil": 100.0}, None)
    assert sig is not None and (sig.alert_type, sig.level, sig.x_eligible) == ("OIL", "L2", True)
    sig = _oil_alert({"oil": 90.0}, {"oil": 80.0})
    assert sig is not None and (sig.alert_type, sig.level, sig.x_eligible) == ("OIL", "L1", False)


def test_vix_alert_none_returns_none():
    assert _vix_alert({"vix": None}, None) is None
    assert _vix_alert({}, None) is None
    # prev_snapshot.vix가 None이어도 급등 계산에서 죽지 않는다
    sig = _vix_alert({"vix": 30.0}, {"vix": None})
    assert sig is not None and sig.alert_type == "VIX"


def test_spy_alert_none_returns_none():
    assert _spy_alert({"sp500": None}) is None
    assert _spy_alert({}) is None


def test_crisis_alert_none_values_returns_none():
    assert _crisis_alert({"vix": None, "sp500": None, "us10y": None}) is None
    assert _crisis_alert({"vix": 35.0, "sp500": None, "us10y": None}) is None


def test_fed_shock_alert_with_none_values_does_not_crash():
    spy_sig = _spy_alert({"sp500": -5.0})
    assert spy_sig is not None
    sig = _fed_shock_alert(spy_sig, True, {"sp500": None, "vix": None})
    assert sig is not None and sig.alert_type == "FED_SHOCK"


def test_vix_countdown_alert_none_returns_none():
    assert _vix_countdown_alert({"vix": None}, None) is None
    assert _vix_countdown_alert({"vix": None}, {"vix": 20.0}) is None


def test_run_alert_engine_with_observed_none_oil_does_not_crash():
    snapshot = {
        "sp500": -1.1, "nasdaq": -0.5, "vix": 17.16, "us10y": 4.1,
        "oil": None, "dollar_index": 98.5, "gold": None, "gold_change": None,
    }
    alerts = run_alert_engine(snapshot, {}, prev_snapshot={"oil": 80.0, "vix": 16.0})
    assert alerts == []


def test_run_alert_engine_all_snapshot_none_does_not_crash():
    snapshot = {
        "sp500": None, "nasdaq": None, "vix": None, "us10y": None,
        "oil": None, "dollar_index": None, "gold": None, "gold_change": None,
    }
    alerts = run_alert_engine(snapshot, {}, prev_snapshot={"vix": None, "oil": None})
    assert alerts == []
