"""X Engage 순수 함수 — 판정·연승·문구·시각 계산 (I/O 없음, 단위 테스트 대상)."""
from __future__ import annotations

import hashlib
import math
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from engines.x_engage.config import (
    DISCLAIMER,
    FLAT_THRESHOLD_PCT,
    POLL_APPROVAL_DEADLINE_ET,
    POLL_CLOSE_ET,
    RESULT_APPROVAL_DEADLINE_KST,
)

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")

WEEKDAY_KO = "월화수목금토일"
OUTCOME_LABEL = {"bull": "황소 🐂", "bear": "곰 🐻", "flat": "무승부(보합)"}


# ── 세션 날짜 ─────────────────────────────────────────────────

def session_date_et(now_utc: datetime) -> date:
    """현재 시각의 미국 동부 날짜 = 대상 정규장 세션 날짜.

    - 투표 생성(KST 21:00) = ET 같은 날 아침 → 그날 밤(KST) 열리는 세션
    - 결과 생성(KST 07:30) = ET 전날 저녁 → 방금 끝난 세션
    """
    return now_utc.astimezone(ET).date()


def is_weekend(d: date) -> bool:
    return d.weekday() >= 5


# ── 판정 ─────────────────────────────────────────────────────

def judge(change_pct: float) -> str:
    """S&P 500 등락률(%) → bull / bear / flat."""
    v = round(float(change_pct), 6)
    if abs(v) < FLAT_THRESHOLD_PCT:
        return "flat"
    return "bull" if v > 0 else "bear"


def streak(current: str, previous_outcomes: list[str]) -> int:
    """current 를 포함한 연승 수. previous_outcomes 는 최근 세션부터 과거 순.

    보합(flat)은 연승을 끊고, 보합 자체는 0을 돌려준다.
    """
    if current == "flat":
        return 0
    n = 1
    for o in previous_outcomes:
        if o == current:
            n += 1
        else:
            break
    return n


# ── 시각 ─────────────────────────────────────────────────────

def _et_at(d: date, hm: tuple[int, int]) -> datetime:
    return datetime.combine(d, time(hm[0], hm[1]), tzinfo=ET)


def poll_approval_deadline(session: date) -> datetime:
    return _et_at(session, POLL_APPROVAL_DEADLINE_ET).astimezone(timezone.utc)


def poll_close_at(session: date) -> datetime:
    return _et_at(session, POLL_CLOSE_ET).astimezone(timezone.utc)


def poll_duration_minutes(post_at_utc: datetime, session: date) -> int | None:
    """게시 시각부터 개장까지 분. 5분 미만이면 None(게시하지 않음). 상한 10080(X API)."""
    remain = (poll_close_at(session) - post_at_utc).total_seconds() / 60
    if remain < 5:
        return None
    return int(min(10080, math.floor(remain)))


def result_approval_deadline(now_utc: datetime) -> datetime:
    kst_today = now_utc.astimezone(KST).date()
    h, m = RESULT_APPROVAL_DEADLINE_KST
    return datetime.combine(kst_today, time(h, m), tzinfo=KST).astimezone(timezone.utc)


# ── 문구 ─────────────────────────────────────────────────────

def _md(d: date) -> str:
    return f"{d.month}/{d.day}({WEEKDAY_KO[d.weekday()]})"


def _pct(v: float) -> str:
    return f"{v:+.2f}%"


def streak_line(outcome: str, n: int) -> str:
    if outcome == "flat" or n <= 0:
        return ""
    who = "황소" if outcome == "bull" else "곰"
    return f"{who} {n}연승 중" if n >= 2 else f"{who} 승리"


def compose_poll(session: date, last_outcome: str | None, last_streak: int) -> str:
    """투표 본문. 세션 날짜와 직전 결과가 매일 달라 같은 글이 반복되지 않는다."""
    lines = [f"🐂 vs 🐻 {_md(session)} 밤 미장, 누가 이길까요?", ""]
    if last_outcome:
        sl = streak_line(last_outcome, last_streak)
        lines.append(f"지난 세션: {OUTCOME_LABEL[last_outcome]}" + (f" · {sl}" if sl and last_streak >= 2 else ""))
    lines.append("S&P 500 종가 기준 · 투표는 개장 전 마감, 결과는 내일 아침")
    lines += ["", DISCLAIMER]
    return "\n".join(lines)


def vote_line(votes: dict[str, int] | None, outcome: str) -> str:
    """votes = {"bull": n, "bear": n}. 집계 실패·0표·보합이면 빈 문자열."""
    if not votes:
        return ""
    total = int(votes.get("bull", 0)) + int(votes.get("bear", 0))
    if total <= 0 or outcome == "flat":
        return ""
    hit = int(votes.get(outcome, 0))
    return f"투표 {total}명 중 적중 {round(hit * 100 / total)}%"


def compose_result(session: date, sp500_pct: float, nasdaq_pct: float | None,
                   outcome: str, n_streak: int, votes: dict[str, int] | None) -> str:
    head = "보합 — 무승부" if outcome == "flat" else f"{OUTCOME_LABEL[outcome]} 승리"
    lines = [f"📊 {_md(session)} 미장 결과: {head}", ""]
    idx = f"S&P 500 {_pct(sp500_pct)}"
    if nasdaq_pct is not None:
        idx += f" · 나스닥 {_pct(nasdaq_pct)}"
    lines.append(idx)
    sl = streak_line(outcome, n_streak)
    if sl and n_streak >= 2:
        lines.append(sl)
    vl = vote_line(votes, outcome)
    if vl:
        lines.append(vl)
    lines += ["", "다음 투표는 오늘 밤 9시", DISCLAIMER]
    return "\n".join(lines)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
