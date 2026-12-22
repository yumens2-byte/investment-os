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


def _client():
    from db.supabase_client import get_client
    return get_client()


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
