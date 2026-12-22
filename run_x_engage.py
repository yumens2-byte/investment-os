"""
run_x_engage.py — X 승인 후 게시(예측 투표 + 결과 답글) 실행기
================================================================
단계
  gen_poll   : (KST 평일 21:00) 오늘 밤 세션 투표 초안 생성 → 텔레그램 승인 요청
  gen_result : (KST 화~토 07:30) 방금 끝난 세션 결과 답글 초안 생성 → 승인 요청
  publish    : (10분 간격) 승인 결과 반영 → 만료 처리 → 승인된 건만 게시(live) / shadow_done(shadow)

스위치
  X_ENGAGE_ENABLED=true 가 아니면 즉시 종료.
  X_ENGAGE_MODE = dry_run | shadow | live (기본·미지 값 dry_run)

원칙
  • 승인 없이는 게시하지 않는다. 승인 1회 = 게시 1건(조건부 전이로 중복 차단).
  • 게시 시각을 일부러 흩뜨리는 장치는 두지 않는다. 승인 확인 즉시 게시한다.
  • 자동 좋아요·팔로우·인용·타인 글 답글 없음. 답글은 우리 투표 게시물에만 단다.

사용
  python -m run_x_engage --step gen_poll
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timezone
from typing import Any

from engines.x_engage import compose
from engines.x_engage.config import (
    ITEM_POLL,
    ITEM_RESULT,
    POLICY_VERSION,
    POLL_OPTIONS,
    ST_APPROVED,
    ST_AWAITING,
    ST_FAILED,
    ST_HELD,
    ST_POSTED,
    ST_POSTING,
    ST_SHADOW_DONE,
    get_mode,
    is_enabled,
)

logger = logging.getLogger("x_engage")

VERSION = "0.1.0"

# 종료코드 78(EX_CONFIG): x_engage_queue 테이블 미적용 — 코드 고장이 아니라 마스터의 SQL 적용 대기.
# GitHub Actions 에서는 실패·경보 반복을 막기 위해 ::warning 주석·요약만 남기고 0으로 끝낸다(_report_schema_not_ready).
EXIT_SCHEMA_NOT_READY = 78


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _kst(dt: datetime) -> str:
    return dt.astimezone(compose.KST).strftime("%m-%d %H:%M")


def _is_market_day(d: date) -> tuple[bool, str]:
    if compose.is_weekend(d):
        return False, "weekend"
    from config.us_market_holidays import is_us_market_holiday
    hol, name = is_us_market_holiday(d)
    return (not hol), (name or "")


# ── 직전 결과 ─────────────────────────────────────────────────

def _last_outcome(store, session: date) -> tuple[str | None, int]:
    outs = store.recent_outcomes(before=session)
    if not outs:
        return None, 0
    return outs[0], compose.streak(outs[0], outs[1:])


# ── 공통: 대기열 등록 + 승인 요청 ─────────────────────────────

def _enqueue(row: dict[str, Any], mode: str, store, gate) -> dict[str, Any]:
    if mode == "dry_run":
        logger.info("[XEngage] DRY_RUN 초안:\n%s", row["body"])
        return {"result": "dry_run", "body": row["body"]}
    item = store.insert_item(row)
    if not item:
        return {"result": "db_insert_failed"}
    expires = datetime.fromisoformat(item["approval_expires_at"])
    try:
        mid = gate.request_approval(item, mode, _kst(expires))
        store.update_item(item["id"], {"tg_message_id": mid})
    except Exception as e:
        logger.error(f"[XEngage] 승인 요청 실패 → failed: {e}")
        store.update_item(item["id"], {"status": ST_FAILED, "error": f"approval_request: {e}"[:500]})
        return {"result": "approval_request_failed"}
    return {"result": "awaiting_approval", "id": item["id"]}


# ── gen_poll ─────────────────────────────────────────────────

def gen_poll(now: datetime, mode: str, store, gate) -> dict[str, Any]:
    session = compose.session_date_et(now)
    ok, why = _is_market_day(session)
    if not ok:
        return {"result": "skip_non_market_day", "reason": why, "session": str(session)}
    if now >= compose.poll_approval_deadline(session):
        return {"result": "skip_too_late", "session": str(session)}
    if mode != "dry_run" and store.get_item(ITEM_POLL, session):
        return {"result": "skip_exists", "session": str(session)}

    last, n = _last_outcome(store, session) if mode != "dry_run" else (None, 0)
    body = compose.compose_poll(session, last, n)
    row = {
        "item_type": ITEM_POLL,
        "session_date": session.isoformat(),
        "status": ST_AWAITING,
        "mode": mode,
        "body": body,
        "poll_options": list(POLL_OPTIONS),
        "text_hash": compose.text_hash(body),
        "approval_expires_at": compose.poll_approval_deadline(session).isoformat(),
        "policy_version": POLICY_VERSION,
    }
    return _enqueue(row, mode, store, gate)


# ── gen_result ───────────────────────────────────────────────

def gen_result(now: datetime, mode: str, store, gate, market, xc) -> dict[str, Any]:
    session = compose.session_date_et(now)
    ok, why = _is_market_day(session)
    if not ok:
        return {"result": "skip_non_market_day", "reason": why, "session": str(session)}

    poll = store.get_item(ITEM_POLL, session) if mode != "dry_run" else None
    if mode != "dry_run":
        if not poll or poll.get("status") not in (ST_POSTED, ST_SHADOW_DONE):
            return {"result": "skip_no_poll", "session": str(session)}
        if store.get_item(ITEM_RESULT, session):
            return {"result": "skip_exists", "session": str(session)}

    sp = market.session_change_pct(market.SP500, session)
    if sp is None:
        return {"result": "skip_no_market_data", "session": str(session)}
    nq = market.session_change_pct(market.NASDAQ, session)

    outcome = compose.judge(sp)
    prev = store.recent_outcomes(before=session) if mode != "dry_run" else []
    n = compose.streak(outcome, prev)

    votes = None
    if mode == "live" and poll and poll.get("x_post_id"):
        votes = xc.fetch_poll_votes(poll["x_post_id"], poll.get("poll_options") or list(POLL_OPTIONS))

    body = compose.compose_result(session, sp, nq, outcome, n, votes)
    row = {
        "item_type": ITEM_RESULT,
        "session_date": session.isoformat(),
        "status": ST_AWAITING,
        "mode": mode,
        "body": body,
        "outcome": outcome,
        "reply_to_queue_id": poll["id"] if poll else None,
        "reply_to_post_id": poll.get("x_post_id") if poll else None,
        "payload": {"sp500_pct": sp, "nasdaq_pct": nq, "streak": n, "votes": votes},
        "text_hash": compose.text_hash(body),
        "approval_expires_at": compose.result_approval_deadline(now).isoformat(),
        "policy_version": POLICY_VERSION,
    }
    return _enqueue(row, mode, store, gate)


# ── publish ──────────────────────────────────────────────────

def latest_decisions(decisions: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """같은 건에 버튼을 여러 번 눌렀으면 마지막 결정만 쓴다(업데이트 순서 = 누른 순서)."""
    out: dict[int, dict[str, Any]] = {}
    for d in decisions:
        out[d["item_id"]] = d
    return out


def apply_decisions(now: datetime, store, gate) -> list[dict[str, Any]]:
    waiting = {int(i["id"]): i for i in store.awaiting_items()}
    if not waiting:
        return []
    applied = []
    for item_id, d in latest_decisions(gate.poll_decisions()).items():
        item = waiting.get(item_id)
        if not item:
            continue
        if datetime.fromisoformat(item["approval_expires_at"]) <= now:
            continue  # 만료 처리에 맡김
        new_status = ST_APPROVED if d["decision"] == "APPROVED" else ST_HELD
        if new_status == item["status"]:
            continue
        if store.transition(item_id, item["status"], {
            "status": new_status,
            "decided_at": now.isoformat(),
            "decided_by": d.get("decided_by"),
        }):
            note = "✅ 승인됨 — 게시 진행" if new_status == ST_APPROVED else "⏸ 보류됨 — 게시 안 함"
            gate.acknowledge(d, note)
            applied.append({"id": item_id, "status": new_status})
    return applied


def _record_viral_log(item: dict[str, Any], post_id: str) -> str | None:
    """Viral Performance Tracker 측정 대상으로 등록 + 자동 삭제 보호."""
    try:
        from db.viral_log_store import ViralLog, save_log, update_log_protected

        log_id = save_log(ViralLog(
            publish_date=datetime.now(compose.KST).date().isoformat(),
            session="x_engage",
            target_segment="x_engage",
            conflict_axis=item["item_type"],
            is_published=True,
            tweet_id=post_id,
            thread_ids=[post_id],
            policy_version=POLICY_VERSION,
            reasoning_json={"x_engage_queue_id": item["id"], "session_date": item["session_date"]},
        ))
        if log_id:
            update_log_protected(log_id, True)
        return log_id
    except Exception as e:
        logger.warning(f"[XEngage] viral_logs 등록 실패(게시는 유지): {e}")
        return None


def post_approved(now: datetime, mode: str, store, xc) -> list[dict[str, Any]]:
    results = []
    for item in store.approved_items():
        item_id = int(item["id"])
        if datetime.fromisoformat(item["approval_expires_at"]) <= now:
            continue
        if mode != "live":
            if store.transition(item_id, ST_APPROVED, {"status": ST_SHADOW_DONE}):
                results.append({"id": item_id, "result": ST_SHADOW_DONE})
            continue

        duration = None
        if item["item_type"] == ITEM_POLL:
            duration = compose.poll_duration_minutes(now, date.fromisoformat(item["session_date"]))
            if duration is None:
                store.transition(item_id, ST_APPROVED, {"status": "expired", "error": "poll_window_closed"})
                results.append({"id": item_id, "result": "expired"})
                continue
        elif not item.get("reply_to_post_id"):
            store.transition(item_id, ST_APPROVED, {"status": ST_FAILED, "error": "no_reply_target"})
            results.append({"id": item_id, "result": ST_FAILED})
            continue

        # 게시 직전 선점 — 동시 실행이 같은 건을 두 번 올리지 못하게 한다.
        if not store.transition(item_id, ST_APPROVED, {"status": ST_POSTING}):
            continue
        try:
            if item["item_type"] == ITEM_POLL:
                post_id = xc.post_poll(item["body"], item["poll_options"], duration)
            else:
                post_id = xc.post_reply(item["body"], item["reply_to_post_id"])
        except Exception as e:
            # 재시도하지 않는다: 실제로는 올라갔을 수 있으므로 사람이 확인한다.
            store.update_item(item_id, {"status": ST_FAILED, "error": f"post: {e}"[:500]})
            results.append({"id": item_id, "result": ST_FAILED})
            continue
        log_id = _record_viral_log(item, post_id)
        store.update_item(item_id, {"status": ST_POSTED, "x_post_id": post_id,
                                    "posted_at": now.isoformat(), "viral_log_id": log_id})
        results.append({"id": item_id, "result": ST_POSTED, "x_post_id": post_id})
    return results


def publish(now: datetime, mode: str, store, gate, xc) -> dict[str, Any]:
    if mode == "dry_run":
        return {"result": "dry_run"}
    applied = apply_decisions(now, store, gate)
    expired = store.expire_overdue(now.isoformat())
    posted = post_approved(now, mode, store, xc)
    return {"applied": applied, "expired": expired, "posted": posted}


# ── main ─────────────────────────────────────────────────────

def _report_schema_not_ready(exc: Exception) -> int:
    """SQL 미적용(PGRST205)은 코드 고장이 아니라 설정 대기다.

    GitHub Actions(GITHUB_ACTIONS=true)에서는 10분 간격 publish 크론이 실패·
    텔레그램 경보를 반복하지 않도록 경고 주석(::warning)과 실행 요약만 남기고 0으로 끝낸다.
    로컬 CLI 에서는 구분 가능하도록 종료코드 78(EX_CONFIG)을 돌려준다.
    워크플로 파일은 바꾸지 않는다.
    """
    logger.error("[XEngage] 설정 미완료: %s", exc)
    if os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        print(f"::warning title=X Engage 설정 미완료::{exc}")
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            try:
                with open(summary_path, "a", encoding="utf-8") as fh:
                    fh.write("## ⚠️ X Engage 설정 미완료 — SQL 미적용\n\n")
                    fh.write(f"- {exc}\n")
            except OSError as werr:  # 요약 쓰기 실패로 안내 자체를 잃지 않는다
                logger.warning("[XEngage] 실행 요약 쓰기 실패: %s", werr)
        logger.error("[XEngage] 실행 생략(exit 0) — SQL 적용 후 다음 크론부터 정상 동작합니다")
        return 0
    logger.error("[XEngage] 실행 중단(exit %s) — db/x_engage_schema.sql 적용 후 다시 실행됩니다",
                 EXIT_SCHEMA_NOT_READY)
    return EXIT_SCHEMA_NOT_READY


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # 네트워크 로거가 요청 URL(텔레그램 봇 토큰 포함)을 찍지 않게 한다 (STD-SEC-01)
    for name in ("hpack", "httpcore", "httpx", "h2", "hyperframe", "urllib3", "requests"):
        logging.getLogger(name).setLevel(logging.WARNING)
    p = argparse.ArgumentParser()
    p.add_argument("--step", required=True, choices=["gen_poll", "gen_result", "publish"])
    args = p.parse_args(argv)

    if not is_enabled():
        logger.info("[XEngage] X_ENGAGE_ENABLED != true → 종료")
        return 0
    mode = get_mode()
    logger.info(f"[XEngage] v{VERSION} step={args.step} mode={mode}")

    from engines.x_engage import approval_gate as gate
    from engines.x_engage import market
    from engines.x_engage import queue_store as store
    from engines.x_engage import x_client as xc

    if mode != "dry_run":
        try:
            store.ensure_table()
        except store.SchemaNotReady as exc:
            return _report_schema_not_ready(exc)

    now = _now()
    if args.step == "gen_poll":
        out = gen_poll(now, mode, store, gate)
    elif args.step == "gen_result":
        out = gen_result(now, mode, store, gate, market, xc)
    else:
        out = publish(now, mode, store, gate, xc)
    logger.info(f"[XEngage] 결과: {out}")
    return 1 if out.get("result") in ("db_insert_failed", "approval_request_failed") else 0


if __name__ == "__main__":
    sys.exit(main())
