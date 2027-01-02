"""feebiz/ledger.py — DB 저장소와 비용 원장 (DN2027_0156).

REST 호출·키 처리는 gen/nuna_weekly/db.py 의 RestStore 를 재사용하고, 접근 가능한 테이블만 바꾼다.
    쓰기: feebiz_episodes · feebiz_targets · feebiz_costs · feebiz_metrics
    읽기: 위 4개 + feebiz_copies · nuna_publish_targets
회차·채널 상태는 '현재 상태가 일치할 때만' 바꾸는 조건부 UPDATE 로 이중 실행을 막는다.
MemoryStore 는 테스트용으로 같은 규칙을 구현한다.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from gen.nuna_weekly import db as nuna_db
from gen.nuna_weekly import secret_env

from . import config

VERSION = "1.1.0"
log = logging.getLogger("feebiz.ledger")

WRITE_TABLES = frozenset({"feebiz_episodes", "feebiz_targets", "feebiz_costs", "feebiz_metrics"})
READ_TABLES = WRITE_TABLES | {"feebiz_copies", "nuna_publish_targets"}
StoreError = nuna_db.StoreError


class TableMissing(StoreError):
    """테이블이 아직 만들어지지 않음."""


class BudgetExceeded(StoreError):
    """비용 상한 초과 — 호출 전에 중단."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def safe_error(text: Any, limit: int = 300) -> str:
    return secret_env.redact(text, limit)


def month_start_iso() -> str:
    return datetime.now(config.KST).replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()


class RestStore:
    def __init__(self, rest: Any = None) -> None:
        # 연결 오류 문구에는 URL 이 아니라 호스트만 나오므로 호스트를 따로 등록해야 가려진다
        secret_env.register(urlsplit(secret_env.optional("SUPABASE_URL") or "").hostname)
        self._rest = rest or nuna_db.RestStore()

    def _call(self, method: str, table: str, *, params: Mapping[str, str] | None = None, body: Any = None,
              prefer: str | None = None) -> Any:
        if table not in (READ_TABLES if method == "GET" else WRITE_TABLES):
            raise StoreError(f"허용되지 않은 테이블 접근: {method} {table}")
        try:
            return self._rest._call(method, table, params=params, body=body, prefer=prefer)
        except StoreError as e:
            if "PGRST205" in str(e) or "42P01" in str(e) or "DB HTTP 404" in str(e):
                raise TableMissing(f"테이블 없음: {table} — feebiz/sql/feebiz_001_tables.sql 적용 전") from None
            raise

    def _patch(self, table: str, params: dict[str, str], body: dict[str, Any]) -> bool:
        return bool(self._call("PATCH", table, params=params, body=body | {"updated_at": now_iso()},
                               prefer="return=representation"))

    # ── 회차 ──
    def create_episode(self, row: dict[str, Any]) -> None:
        self._call("POST", "feebiz_episodes", params={"on_conflict": "episode_id"}, body=row,
                   prefer="resolution=ignore-duplicates,return=minimal")

    def week_episodes(self, week_start: date) -> list[dict[str, Any]]:
        return self._call("GET", "feebiz_episodes", params={
            "week_start": f"eq.{week_start.isoformat()}", "select": "*", "order": "scheduled_for"}) or []

    def episodes_by_status(self, statuses: Iterable[str], since: str, until: str) -> list[dict[str, Any]]:
        return self._call("GET", "feebiz_episodes", params={
            "status": f"in.({','.join(statuses)})", "select": "*", "order": "scheduled_for",
            "and": f'(scheduled_for.gte."{since}",scheduled_for.lte."{until}")'}) or []

    def recent_symbols(self, before: date, since: date) -> list[str]:
        rows = self._call("GET", "feebiz_episodes", params={
            "topic": "eq.fx_flip", "select": "facts_json,status", "order": "publish_date.desc",
            "status": "not.in.(PLANNED,SKIPPED)",
            "and": f"(publish_date.lt.{before.isoformat()},publish_date.gte.{since.isoformat()})"}) or []
        return [r["facts_json"]["symbol"] for r in rows if (r.get("facts_json") or {}).get("symbol")]

    def transition(self, episode_id: str, expect: str, new: str, fields: dict[str, Any] | None = None) -> bool:
        return self._patch("feebiz_episodes", {"episode_id": f"eq.{episode_id}", "status": f"eq.{expect}"},
                           dict(fields or {}) | {"status": new})

    def note_episode(self, episode_id: str, error: str) -> None:
        self._patch("feebiz_episodes", {"episode_id": f"eq.{episode_id}"}, {"last_error": safe_error(error)})

    def mark_rechecked(self, episode_id: str, at: str) -> None:
        self._patch("feebiz_episodes", {"episode_id": f"eq.{episode_id}"}, {"rechecked_at": at})

    def get_copy(self, episode_id: str) -> dict[str, Any] | None:
        rows = self._call("GET", "feebiz_copies", params={"episode_id": f"eq.{episode_id}", "select": "*"})
        return rows[0] if rows else None

    # ── 채널 ──
    def create_target(self, row: dict[str, Any]) -> None:
        self._call("POST", "feebiz_targets", params={"on_conflict": "episode_id,platform"}, body=row,
                   prefer="resolution=ignore-duplicates,return=minimal")

    def list_targets(self, episode_id: str) -> list[dict[str, Any]]:
        return self._call("GET", "feebiz_targets", params={
            "episode_id": f"eq.{episode_id}", "select": "*", "order": "platform"}) or []

    def move_target(self, episode_id: str, platform: str, expect: str, new: str,
                    fields: dict[str, Any] | None = None) -> bool:
        return self._patch("feebiz_targets", {"episode_id": f"eq.{episode_id}", "platform": f"eq.{platform}",
                                              "status": f"eq.{expect}"}, dict(fields or {}) | {"status": new})

    # ── 비용 ──
    def spent_krw(self, episode_id: str | None = None) -> float:
        # 환불·취소 상태를 두지 않으므로 모든 행이 상한에 포함된다. 1,000행 제한에 걸리지 않게 월로 좁힌다.
        params = {"select": "krw", "limit": "1000"}
        params |= {"episode_id": f"eq.{episode_id}"} if episode_id else {"created_at": f"gte.{month_start_iso()}"}
        rows = self._call("GET", "feebiz_costs", params=params) or []
        if len(rows) >= 1000:
            raise StoreError("비용 원장 행이 너무 많아 합계를 신뢰할 수 없음")
        return sum(float(r["krw"]) for r in rows)

    def add_cost(self, row: dict[str, Any]) -> int:
        rows = self._call("POST", "feebiz_costs", body=row, prefer="return=representation")
        return int(rows[0]["id"])

    def settle_cost(self, cost_id: int, fields: dict[str, Any]) -> bool:
        return self._patch("feebiz_costs", {"id": f"eq.{int(cost_id)}", "state": "eq.reserved"},
                           fields | {"state": "charged"})

    # ── 성과 ──
    def list_metrics(self, post_ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = ",".join(post_ids)
        return self._call("GET", "feebiz_metrics", params={
            "post_id": f"in.({ids})", "select": "source,platform,post_id,checkpoint_h"}) or [] if ids else []

    def add_metric(self, row: dict[str, Any], replace: bool = False) -> None:
        how = "merge" if replace else "ignore"
        self._call("POST", "feebiz_metrics", params={"on_conflict": "source,platform,post_id,checkpoint_h"},
                   body=row, prefer=f"resolution={how}-duplicates,return=minimal")

    def nuna_targets(self) -> list[dict[str, Any]]:
        return self._call("GET", "nuna_publish_targets", params={
            "zernio_post_id": "not.is.null", "order": "episode_id,platform", "limit": "1000",
            "select": "episode_id,platform,key_alias,zernio_post_id,platform_post_url"}) or []


class MemoryStore:
    """테스트용 저장소. writes 로 쓰기 횟수를 센다."""

    def __init__(self) -> None:
        self.episodes: dict[str, dict[str, Any]] = {}
        self.copies: dict[str, dict[str, Any]] = {}
        self.targets: dict[tuple[str, str], dict[str, Any]] = {}
        self.costs: list[dict[str, Any]] = []
        self.metrics: dict[tuple, dict[str, Any]] = {}
        self.nuna: list[dict[str, Any]] = []
        self.writes = 0

    def create_episode(self, row):
        self.writes += 1
        self.episodes.setdefault(row["episode_id"], {"facts_json": None, "media_json": None, "last_error": None, "rechecked_at": None, **row})

    def week_episodes(self, week_start):
        rows = [dict(e) for e in self.episodes.values() if e["week_start"] == week_start.isoformat()]
        return sorted(rows, key=lambda e: e["scheduled_for"])

    def episodes_by_status(self, statuses, since, until):
        lo, hi = datetime.fromisoformat(since), datetime.fromisoformat(until)
        rows = [dict(e) for e in self.episodes.values()
                if e["status"] in set(statuses) and lo <= datetime.fromisoformat(e["scheduled_for"]) <= hi]
        return sorted(rows, key=lambda e: e["scheduled_for"])

    def recent_symbols(self, before, since):
        rows = [e for e in self.episodes.values() if e["topic"] == "fx_flip"
                and e["status"] not in ("PLANNED", "SKIPPED")
                and since.isoformat() <= e["publish_date"] < before.isoformat()]
        return [e["facts_json"]["symbol"] for e in sorted(rows, key=lambda e: e["publish_date"], reverse=True)]

    def transition(self, episode_id, expect, new, fields=None):
        self.writes += 1
        e = self.episodes[episode_id]
        if e["status"] != expect:
            return False
        e.update(fields or {})
        e["status"] = new
        return True

    def note_episode(self, episode_id, error):
        self.writes += 1
        self.episodes[episode_id]["last_error"] = safe_error(error)

    def mark_rechecked(self, episode_id, at):
        self.writes += 1
        self.episodes[episode_id]["rechecked_at"] = at

    def get_copy(self, episode_id):
        return self.copies.get(episode_id)

    def create_target(self, row):
        self.writes += 1
        self.targets.setdefault((row["episode_id"], row["platform"]), {"post_id": None, **row})

    def list_targets(self, episode_id):
        return [dict(t) for (e, _), t in sorted(self.targets.items()) if e == episode_id]

    def move_target(self, episode_id, platform, expect, new, fields=None):
        self.writes += 1
        t = self.targets[(episode_id, platform)]
        if t["status"] != expect:
            return False
        t.update(fields or {})
        t["status"] = new
        return True

    def spent_krw(self, episode_id=None):
        return sum(c["krw"] for c in self.costs if episode_id in (None, c["episode_id"]))

    def add_cost(self, row):
        self.writes += 1
        self.costs.append({"id": len(self.costs) + 1, **row})
        return len(self.costs)

    def settle_cost(self, cost_id, fields):
        self.writes += 1
        c = self.costs[cost_id - 1]
        if c["state"] != "reserved":
            return False
        c.update(fields | {"state": "charged"})
        return True

    def list_metrics(self, post_ids):
        ids = set(post_ids)
        return [dict(m) for m in self.metrics.values() if m["post_id"] in ids]

    def add_metric(self, row, replace=False):
        self.writes += 1
        key = (row["source"], row["platform"], row["post_id"], row["checkpoint_h"])
        if replace or key not in self.metrics:
            self.metrics[key] = dict(row)

    def nuna_targets(self):
        return [dict(t) for t in self.nuna]


# ── 비용 게이트 ───────────────────────────────────────────────────
def tts_usd(in_tokens: float, out_tokens: float) -> float:
    return (in_tokens * config.PRICE_TTS_IN_PER_MTOK + out_tokens * config.PRICE_TTS_OUT_PER_MTOK) / 1e6


def reserve(store: Any, episode_id: str, step: str, model: str, units: float, usd: float, fx_rate: float) -> int:
    """유료 호출 전 상한 검사 후 추정액을 원장에 적는다. 기록에 실패하면 예외 — 호출하지 않는다."""
    need = round(usd * fx_rate, 2)
    ep, month = store.spent_krw(episode_id), store.spent_krw()
    if ep + need > config.BUDGET_EPISODE_KRW:
        raise BudgetExceeded(f"회차 상한 초과: 누계 {ep:.1f} + 추정 {need:.1f} > {config.BUDGET_EPISODE_KRW}원")
    if month + need > config.BUDGET_MONTH_KRW:
        raise BudgetExceeded(f"월 상한 초과: 누계 {month:.1f} + 추정 {need:.1f} > {config.BUDGET_MONTH_KRW}원")
    return store.add_cost({"episode_id": episode_id, "step": step, "model": model, "units": units,
                           "usd": round(usd, 6), "fx_rate": round(fx_rate, 2), "krw": need, "state": "reserved"})


def settle(store: Any, cost_id: int, units: float, usd: float, fx_rate: float) -> float:
    """실측으로 정산한다. 정산 기록에 실패하면 추정액이 원장에 남아 상한에 계속 포함된다."""
    krw = round(usd * fx_rate, 2)
    try:
        store.settle_cost(cost_id, {"units": units, "usd": round(usd, 6), "krw": krw})
    except StoreError as e:
        log.error("비용 정산 기록 실패(추정액 유지): %s", safe_error(e))
    return krw
