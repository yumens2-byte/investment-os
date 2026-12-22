"""X Engage 설정 — 모드·스위치·상수 (단일 출처).

모드
  dry_run : 생성물만 로그. DB·텔레그램·X 호출 0건.
  shadow  : 대기열 저장 + 텔레그램 승인 카드 전송. 승인해도 X에 게시하지 않고 shadow_done 으로 끝낸다.
  live    : 승인된 건만 X에 1회 게시.
알 수 없는 값·빈 값은 dry_run 으로 강등한다(fail-safe).
"""
from __future__ import annotations

import os

MODES = ("dry_run", "shadow", "live")

# 판정: |S&P 500 등락률| < 0.05% 는 보합 (prediction_league 와 같은 기준)
FLAT_THRESHOLD_PCT = 0.05

# 투표 마감: 정규장 개장(09:30 ET) 시각. 개장 후에는 예측이 아니므로 게시하지 않는다.
POLL_CLOSE_ET = (9, 30)
# 투표 승인 마감: 개장 10분 전
POLL_APPROVAL_DEADLINE_ET = (9, 20)
# 결과 답글 승인 마감: 생성일 KST 12:00
RESULT_APPROVAL_DEADLINE_KST = (12, 0)

POLL_OPTIONS = ("황소 🐂 (상승)", "곰 🐻 (하락)")
DISCLAIMER = "투자 참고 정보, 투자 권유 아님"

ITEM_POLL = "poll"
ITEM_RESULT = "poll_result"

# 대기열 상태
ST_AWAITING = "awaiting_approval"
ST_APPROVED = "approved"
ST_HELD = "held"
ST_POSTING = "posting"
ST_POSTED = "posted"
ST_SHADOW_DONE = "shadow_done"
ST_FAILED = "failed"
ST_EXPIRED = "expired"

CALLBACK_PREFIX = "xe"

POLICY_VERSION = "x_engage_v0.1.0"


def is_enabled() -> bool:
    return os.environ.get("X_ENGAGE_ENABLED", "").strip().lower() == "true"


def get_mode() -> str:
    mode = os.environ.get("X_ENGAGE_MODE", "").strip().lower()
    return mode if mode in MODES else "dry_run"
