"""x_engage_queue 원장 — Supabase (스키마: db/x_engage_schema.sql)."""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

from engines.x_engage.config import (
    ITEM_RESULT,
    ST_APPROVED,
    ST_AWAITING,
    ST_EXPIRED,
    ST_FAILED,
    ST_HELD,
)

logger = logging.getLogger(__name__)

TABLE = "x_engage_queue"

# 테이블이 아직 없을 때(PGRST205) 운영자가 해야 할 일 — 로그·PR·설계서와 같은 문구를 쓴다.
MIGRATION_FILE = "db/x_engage_schema.sql"
MIGRATION_HINT = (
    "Supabase에 public.x_engage_queue 테이블이 없습니다(SQL 미적용). "
    f"Supabase SQL Editor에서 {MIGRATION_FILE} 을 실행한 뒤 "
    "NOTIFY pgrst, 'reload schema'; 를 실행하세요. "
    "(적용 순서: docs/x_engage_design.md §5)"
)


class SchemaNotReady(RuntimeError):
    """x_engage_queue 테이블이 없을 때 — 코드 오류가 아니라 운영자 SQL 적용이 필요한 설정 상태."""


def _client():
    from db.supabase_client import get_client
    return get_client()


def _error_code(exc: Exception) -> str | None:
    """postgrest APIError(dict 속성 보유)에서 코드만 꺼낸다."""
    code = getattr(exc, "code", None)
    if code:
        return str(code)
    if isinstance(exc, dict):
        return exc.get("code")
    return None


def is_missing_table_error(exc: Exception) -> bool:
    """PostgREST PGRST205(테이블 없음·스키마 캐시에 없음)인지 판별한다.

    코드가 'x_engage_queue' 대신 다른 테이블을 쓰는 것이 아니다 — PostgREST 힌트의
    `ia_engagement_events` 는 근처의 무관한 테이블을 추천한 것일 뿐이다.
    """
    if _error_code(exc) == "PGRST205":
        return True
    text = str(exc)
    return "PGRST205" in text or "Could not find the table" in text or "in the schema cache" in text


def ensure_table() -> None:
    """읽기 전용 사전 점검 — 테이블이 없으면 SchemaNotReady(적용 안내 포함)를 올린다."""
    try:
        _client().table(TABLE).select("id").limit(1).execute()
    except Exception as exc:  # noqa: BLE001 — 누락(PGRST205)일 때만 안내용 예외로 바꾼다
        if is_missing_table_error(exc):
            raise SchemaNotReady(MIGRATION_HINT) from exc
        raise


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_item(item_type: str, session: date) -> dict[str, Any] | None:
    r = (_client().table(TABLE).select("*")
         .eq("item_type", item_type).eq("session_date", session.isoformat())
         .limit(1).execute())
    return (r.data or [None])[0]


def recent_outcomes(before: date, limit: int = 30) -> list[str]:
    """before 이전 세션의 결과(최근 순). 보합 포함, 실패 생성 제외."""
    r = (_client().table(TABLE).select("session_date,outcome,status")
         .eq("item_type", ITEM_RESULT).lt("session_date", before.isoformat())
         .order("session_date", desc=True).limit(limit).execute())
    return [row["outcome"] for row in (r.data or [])
            if row.get("outcome") and row.get("status") != ST_FAILED]


def insert_item(row: dict[str, Any]) -> dict[str, Any] | None:
    r = _client().table(TABLE).insert(row).execute()
    return (r.data or [None])[0]


def update_item(item_id: int, fields: dict[str, Any]) -> None:
    fields = {**fields, "updated_at": _now_iso()}
    _client().table(TABLE).update(fields).eq("id", item_id).execute()


def transition(item_id: int, from_status: str, fields: dict[str, Any]) -> bool:
    """조건부 상태 전이(CAS). 다른 실행이 먼저 바꿨으면 False."""
    fields = {**fields, "updated_at": _now_iso()}
    r = (_client().table(TABLE).update(fields)
         .eq("id", item_id).eq("status", from_status).execute())
    return bool(r.data)


def awaiting_items() -> list[dict[str, Any]]:
    r = _client().table(TABLE).select("*").in_("status", [ST_AWAITING, ST_HELD]).execute()
    return r.data or []


def approved_items() -> list[dict[str, Any]]:
    r = (_client().table(TABLE).select("*").eq("status", ST_APPROVED)
         .order("created_at").execute())
    return r.data or []


def expire_overdue(now_iso: str) -> int:
    r = (_client().table(TABLE).update({"status": ST_EXPIRED, "updated_at": _now_iso()})
         .in_("status", [ST_AWAITING, ST_HELD, ST_APPROVED])
         .lt("approval_expires_at", now_iso).execute())
    return len(r.data or [])
