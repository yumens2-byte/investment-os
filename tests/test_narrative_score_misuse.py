"""내부점수(1~5)가 VIX·공포탐욕 지수 값으로 발행되지 않는지 검증 (2026-12-25 X 해설 재발 방지)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from engines.narrative_engine import (
    _build_data_block, _build_prompt_v2, _find_score_misuse, generate_narrative,
)

BAD = (
    "Market Score는 전반적으로 양호한 편이나, VIX 지수 1 (Low) 및 공포탐욕 지수 1 "
    "(Extreme Fear)과 같이 위험 회피 심리가 극단적으로 나타납니다."
)
GOOD = "VIX는 14.8로 낮은 반면, 코인 공포탐욕 지수는 15로 극단적 공포 구간입니다."


@pytest.fixture
def data() -> dict:
    return {
        "market_snapshot": {"sp500": 0.71, "vix": 14.82, "us10y": 5.028,
                            "oil": 80.93, "dollar_index": 106.06},
        "market_regime": {"market_regime": "Transition", "market_risk_level": "MEDIUM"},
        "market_score": {"inflation_score": 3},
        "fear_greed": {"value": 15, "label": "Extreme Fear", "source": "alternative.me"},
        "signals": {"volatility_score": 1, "vix_state": "Low", "rate_score": 4,
                    "rate_environment": "Very High Rate", "fear_greed_score": 1,
                    "fear_greed_state": "Extreme Fear"},
        "output_helpers": {"one_line_summary": "요약"},
    }


def test_prompt_uses_actual_values(data):
    block = _build_data_block(data)
    assert "VIX: 실측 14.82 (구간 Low)" in block
    assert "코인 F&G(alternative.me, 주식 지표 아님): 15 (Extreme Fear)" in block
    assert "금리: 내부점수 4/5" in block
    assert "VIX: 1 " not in block and "공포탐욕: 1" not in block
    assert "실측값만 인용" in _build_prompt_v2(data, None, "prose", 4)


def test_prompt_without_fear_greed(data):
    data.pop("fear_greed")
    assert "수집값 없음" in _build_data_block(data)


def test_detects_published_error(data):
    assert len(_find_score_misuse(BAD, data)) == 2


@pytest.mark.parametrize("text", [
    "VIX: 1 (Low)", "VIX(1)", "VIX는 1로 낮습니다", "VIX 지수가 현재 1", "VIX 지수 '1'",
    "공포탐욕: 1 (Extreme Fear)", "공포와 탐욕 지수는 1입니다", "F&G 1",
])
def test_detects_variants(text, data):
    assert _find_score_misuse(text, data)


@pytest.mark.parametrize("text", [
    "VIX 하락과 함께 3대 지수가 상승했습니다", "공포탐욕 지수 하락 속 2개 업종만 올랐습니다",
    "VIX는 3거래일 연속 하락했습니다", GOOD, "VIX 14.82, 공포탐욕 15", "VIX가 3% 내렸습니다", "VIX 내부점수 1점", "VIX 위험점수 1/5",
    "VIX는 5일 연속 하락했습니다", "VIX 15 아래", "VIX가 1.2포인트 하락", "공포와 탐욕 지수 15",
])
def test_no_false_positive(text, data):
    assert _find_score_misuse(text, data) == []


def test_real_low_fear_greed_is_allowed(data):
    data["fear_greed"]["value"] = 5
    assert _find_score_misuse("코인 공포탐욕 지수 5", data) == []
    assert _find_score_misuse("코인 공포탐욕 지수 1", data)


def _run(data, texts):
    replies = [{"success": True, "text": t, "error": None} for t in texts]
    with patch("core.gemini_gateway.is_available", return_value=True), \
         patch("core.gemini_gateway.call", side_effect=replies) as m:
        return generate_narrative(data), m.call_count


def test_regenerates_once(data):
    out, calls = _run(data, [BAD, GOOD])
    assert (out["source"], out["narrative"], calls) == ("gemini", GOOD, 2)


def test_falls_back_when_error_persists(data):
    out, calls = _run(data, [BAD, BAD])
    assert (out["source"], calls) == ("fallback", 2)
    assert "지수 1" not in out["narrative"]


def test_good_text_calls_once(data):
    assert _run(data, [GOOD])[1] == 1
