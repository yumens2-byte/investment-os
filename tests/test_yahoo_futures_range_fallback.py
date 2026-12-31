"""
tests/test_yahoo_futures_range_fallback.py
==========================================
Yahoo v8 chart API 선물 티커(CL=F/GC=F/HG=F) range=5d 빈 응답 fallback 검증.

배경 (2026-12-31 KST):
  Yahoo v8 chart API는 선물 티커에 range=5d를 주면 HTTP 200이지만
  timestamp 0개 · indicators.quote[0] == {} 로 응답한다.
  기존 _fetch_with_requests 는 quote[0]["close"] 를 바로 읽어 KeyError: 'close'.
  (PR #52 머지 후 운영 로그에 남은 [YF] requests fallback 실패 CL=F: 'close')

계약:
  - range=5d 응답이 비어 있으면(timestamp 없음 / quote 비어 있음 / close 없음 /
    유효 종가 2개 미만) range=1mo로 1회만 재시도한다.
  - 5d·1mo 모두 비어 있으면 KeyError 없이 None 을 반환한다.
  - 5d가 정상 응답하면 요청은 1회만 나간다 (기존 동작 유지).
  - 가격은 Yahoo 응답의 실제 종가만 사용한다 (가짜 값 생성 없음).
  - yfinance fallback 도 period="5d"가 비면 period="1mo"로 1회 재시도한다.

외부 호출 없음: requests.get / yfinance.Ticker 모두 가짜 객체로 대체한다.
"""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:  # 로컬 등 yfinance 미설치 환경에서도 import 자체는 통과시킨다
    import yfinance  # noqa: F401
except ImportError:
    sys.modules["yfinance"] = types.ModuleType("yfinance")

from collectors import yahoo_finance as yf_mod  # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# 가짜 응답/티커
# ─────────────────────────────────────────────────────────────────────────────
class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _chart_payload(timestamps, close):
    """Yahoo v8 chart 응답 형태. close=None 이면 quote[0] == {} (선물 5d 실측 형태)."""
    if close is None:
        quote = {}
    else:
        quote = {"open": [1.0] * len(close), "close": close, "volume": [0] * len(close)}
    return {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": "TEST"},
                    "timestamp": timestamps,
                    "indicators": {"quote": [quote]},
                }
            ],
            "error": None,
        }
    }


EMPTY_5D = _chart_payload([], None)


class _FakeRequests:
    """requests.get 대체. range 파라미터별로 지정한 응답을 순서대로 돌려준다."""

    def __init__(self, responses_by_range: dict):
        self.responses_by_range = responses_by_range
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        rng = (params or {}).get("range")
        self.calls.append({"url": url, "params": dict(params or {}), "timeout": timeout})
        resp = self.responses_by_range[rng]
        if isinstance(resp, Exception):
            raise resp
        return resp


@pytest.fixture(autouse=True)
def _no_live_http(monkeypatch):
    def _forbidden(*args, **kwargs):
        raise AssertionError("live HTTP forbidden in tests")

    monkeypatch.setattr("requests.get", _forbidden)


# ─────────────────────────────────────────────────────────────────────────────
# _fetch_with_requests
# ─────────────────────────────────────────────────────────────────────────────
def test_5d_empty_quote_retries_1mo_and_returns_price(monkeypatch):
    """선물: 5d -> HTTP 200 + quote[0] == {} → 1mo 재시도 → 실제 종가 반환."""
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, EMPTY_5D),
            "1mo": _FakeResponse(
                200, _chart_payload(list(range(23)), [75.0 + i for i in range(23)])
            ),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    price = yf_mod._fetch_with_requests("CL=F", "price")

    assert price == 97.0  # 1mo 응답의 마지막 종가 (75 + 22)
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]
    assert all(c["params"]["interval"] == "1d" for c in seam.calls)
    assert "CL=F" in seam.calls[0]["url"]


def test_5d_missing_close_key_retries_1mo_and_returns_change(monkeypatch):
    """5d 응답 quote[0]에 close 키가 없어도 KeyError 없이 1mo로 재시도."""
    quote_without_close = {
        "chart": {
            "result": [
                {
                    "timestamp": [1, 2, 3],
                    "indicators": {"quote": [{"open": [1.0, 2.0, 3.0]}]},
                }
            ]
        }
    }
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, quote_without_close),
            "1mo": _FakeResponse(200, _chart_payload(list(range(5)), [100.0, 110.0, 121.0])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    change = yf_mod._fetch_with_requests("GC=F", "change")

    assert change == round((121.0 - 110.0) / 110.0 * 100, 2)
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]


def test_5d_empty_timestamp_only_retries_1mo(monkeypatch):
    """timestamp가 비어 있으면 close가 있어도 빈 응답으로 보고 1mo 재시도."""
    payload = _chart_payload([], [10.0, 11.0, 12.0])
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, payload),
            "1mo": _FakeResponse(200, _chart_payload([1, 2], [20.0, 22.0])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    assert yf_mod._fetch_with_requests("HG=F", "price") == 22.0
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]


def test_both_5d_and_1mo_empty_returns_none_without_keyerror(monkeypatch, caplog):
    """5d·1mo 모두 빈 응답이면 예외 없이 None."""
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, EMPTY_5D),
            "1mo": _FakeResponse(200, _chart_payload([], [])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    with caplog.at_level("WARNING", logger=yf_mod.logger.name):
        result = yf_mod._fetch_with_requests("CL=F", "price")

    assert result is None
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]
    assert "KeyError" not in caplog.text


def test_5d_success_makes_single_request(monkeypatch):
    """5d가 정상 응답하면 요청은 1회만 (기존 동작 유지)."""
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, _chart_payload([1, 2, 3, 4, 5], [100.0, 102.0, 104.0, 106.0, 110.0])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    assert yf_mod._fetch_with_requests("SPY", "price") == 110.0
    assert len(seam.calls) == 1
    assert seam.calls[0]["params"]["range"] == "5d"


def test_5d_success_change_uses_last_two_closes(monkeypatch):
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, _chart_payload([1, 2, 3], [100.0, None, 105.0])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    # None 종가는 제외 → [100.0, 105.0] → 5.0%
    assert yf_mod._fetch_with_requests("^GSPC", "change") == 5.0
    assert len(seam.calls) == 1


def test_5d_http_error_returns_none_without_retry(monkeypatch):
    """HTTP 200이 아니면 기존처럼 실패(None) — 재시도 없음."""
    seam = _FakeRequests({"5d": _FakeResponse(500, {})})
    monkeypatch.setattr("requests.get", seam.get)

    assert yf_mod._fetch_with_requests("CL=F", "price") is None
    assert len(seam.calls) == 1


def test_1mo_http_error_after_empty_5d_returns_none(monkeypatch):
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, EMPTY_5D),
            "1mo": _FakeResponse(503, {}),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    assert yf_mod._fetch_with_requests("CL=F", "price") is None
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]


# ─────────────────────────────────────────────────────────────────────────────
# yfinance fallback
# ─────────────────────────────────────────────────────────────────────────────
class _FakeSeries:
    def __init__(self, values):
        self.iloc = list(values)


class _FakeHist:
    def __init__(self, closes):
        self._closes = list(closes)
        self.empty = not self._closes
        self.columns = ["Close"]

    def __len__(self):
        return len(self._closes)

    def __getitem__(self, key):
        if key != "Close":
            raise KeyError(key)
        return _FakeSeries(self._closes)


class _FakeTicker:
    def __init__(self, symbol, hist_by_period, calls):
        self.symbol = symbol
        self.hist_by_period = hist_by_period
        self.calls = calls

    def history(self, period=None):
        self.calls.append({"symbol": self.symbol, "period": period})
        return _FakeHist(self.hist_by_period.get(period, []))


def test_yfinance_5d_empty_retries_1mo(monkeypatch):
    calls = []

    def _ticker(symbol):
        return _FakeTicker(
            symbol,
            hist_by_period={"5d": [], "1mo": [80.0, 81.0, 79.5]},
            calls=calls,
        )

    monkeypatch.setattr(yf_mod.yf, "Ticker", _ticker, raising=False)

    assert yf_mod._fetch_with_yfinance("CL=F", "price") == 79.5
    assert [c["period"] for c in calls] == ["5d", "1mo"]


def test_yfinance_both_periods_empty_returns_none(monkeypatch):
    calls = []

    def _ticker(symbol):
        return _FakeTicker(symbol, hist_by_period={"5d": [], "1mo": []}, calls=calls)

    monkeypatch.setattr(yf_mod.yf, "Ticker", _ticker, raising=False)

    assert yf_mod._fetch_with_yfinance("CL=F", "price") is None
    assert [c["period"] for c in calls] == ["5d", "1mo"]


def test_yfinance_5d_success_single_history_call(monkeypatch):
    calls = []

    def _ticker(symbol):
        return _FakeTicker(
            symbol,
            hist_by_period={"5d": [100.0, 105.0], "1mo": [1.0, 2.0]},
            calls=calls,
        )

    monkeypatch.setattr(yf_mod.yf, "Ticker", _ticker, raising=False)

    assert yf_mod._fetch_with_yfinance("SPY", "change") == 5.0
    assert [c["period"] for c in calls] == ["5d"]


# ─────────────────────────────────────────────────────────────────────────────
# _fetch 통합 순서: requests 성공 시 yfinance 미호출
# ─────────────────────────────────────────────────────────────────────────────
def test_fetch_uses_requests_first_and_skips_yfinance(monkeypatch):
    seam = _FakeRequests(
        {
            "5d": _FakeResponse(200, EMPTY_5D),
            "1mo": _FakeResponse(200, _chart_payload(list(range(23)), [70.0, 72.0])),
        }
    )
    monkeypatch.setattr("requests.get", seam.get)

    def _no_yf(symbol):
        raise AssertionError("yfinance must not be called when requests succeeds")

    monkeypatch.setattr(yf_mod.yf, "Ticker", _no_yf, raising=False)

    assert yf_mod._fetch("CL=F", "price") == 72.0
    assert [c["params"]["range"] for c in seam.calls] == ["5d", "1mo"]
