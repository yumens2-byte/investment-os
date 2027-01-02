"""feebiz/metrics.py — 게시 확인과 성과 수집 (DN2027_0156).

발행 24·72·168시간 시점의 누적 성과를 저장한다. 수집이 CHECKPOINT_TOLERANCE_H 넘게 늦으면 그 시점은 비워 둔다.
플랫폼이 주지 않은 지표는 0 이 아니라 null 이다.
NUNA 비교 기준은 조회 시점의 누적값이라 checkpoint_h=0 으로 저장한다(72시간 값이 아님).
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from . import config
from .zernio_v2 import NotFound, PlanError, ZernioError

VERSION = "1.1.0"
log = logging.getLogger("feebiz.metrics")
ACTIVE = ("APPROVED", "SCHEDULED", "PARTIAL", "UNKNOWN", "PUBLISHED")


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def metric_row(source: str, platform: str, post_id: str, checkpoint: int, raw: Mapping[str, Any],
               published_at: str | None, now: datetime) -> dict[str, Any]:
    m = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
    return {"source": source, "platform": platform, "post_id": post_id, "checkpoint_h": checkpoint,
            "published_at": published_at, "collected_at": now.isoformat(),
            **{k: _int(m.get(k)) for k in config.METRIC_KEYS}}


def due_checkpoint(published_at: datetime, now: datetime) -> int | None:
    age = (now - published_at).total_seconds() / 3600
    return next((h for h in config.CHECKPOINTS_H if h <= age <= h + config.CHECKPOINT_TOLERANCE_H), None)


def _time(raw: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _confirm(store: Any, ep: Mapping[str, Any], t: dict[str, Any], client: Any, write: bool) -> None:
    """예약 시각이 지난 채널의 게시 상태를 확인한다."""
    try:
        post = client.get_post(t["post_id"])
    except NotFound:                            # 화면에서 직접 지운 예약 — 매번 다시 알리지 않도록 확정한다
        post = {"platforms": [{"platform": t["platform"], "status": "cancelled"}]}
    leg = next((x for x in post.get("platforms") or [] if x.get("platform") == t["platform"]), {})
    new = {"published": "PUBLISHED", "failed": "FAILED", "cancelled": "CANCELLED"}.get(str(leg.get("status")))
    if not new:
        return
    fields = {"post_url": leg.get("platformPostUrl"), "published_at": leg.get("publishedAt") or ep["scheduled_for"]}
    if new != "PUBLISHED":
        fields = {"last_error": f"Zernio 상태 {leg.get('status')}"}
    if write:
        store.move_target(ep["episode_id"], t["platform"], "SCHEDULED", new, fields)
    t.update(fields, status=new)


def collect(store: Any, client_for: Callable[[str], Any], now: datetime, write: bool) -> dict[str, int]:
    log.info("[feebiz:metrics] v%s 시작", VERSION)
    since = now - timedelta(hours=config.CHECKPOINTS_H[-1] + 2 * config.CHECKPOINT_TOLERANCE_H)
    out = {"episodes": 0, "confirmed": 0, "recorded": 0, "held": 0, "failed": 0}
    wanted: dict[str, list[tuple[dict[str, Any], int]]] = {}
    for ep in store.episodes_by_status(ACTIVE, since.isoformat(), now.isoformat()):
        out["episodes"] += 1
        targets = store.list_targets(ep["episode_id"])
        for t in targets:
            if t["status"] == "SCHEDULED" and t.get("post_id"):
                try:
                    _confirm(store, ep, t, client_for(config.KEY_ALIAS[t["platform"]]), write)
                except PlanError:
                    raise
                except ZernioError as e:
                    log.warning("게시 확인 실패 %s %s: %s", ep["episode_id"], t["platform"], e)
                    out["failed"] += 1
                out["confirmed"] += t["status"] == "PUBLISHED"
                out["failed"] += t["status"] in ("FAILED", "CANCELLED")
            at = _time(t.get("published_at"))
            hour = due_checkpoint(at, now) if at and t["status"] == "PUBLISHED" else None
            if hour:
                wanted.setdefault(config.KEY_ALIAS[t["platform"]], []).append((t, hour))
        states = {t["status"] for t in targets}
        if write and ep["status"] == "SCHEDULED":
            if states == {"PUBLISHED"}:
                store.transition(ep["episode_id"], "SCHEDULED", "PUBLISHED")
            elif states & {"FAILED", "CANCELLED"}:
                store.transition(ep["episode_id"], "SCHEDULED", "PARTIAL", {"last_error": "일부 채널 게시 실패"})
    for alias, items in wanted.items():
        have = {(m["platform"], m["post_id"], m["checkpoint_h"])
                for m in store.list_metrics([t["post_id"] for t, _ in items])}
        todo = {(t["post_id"], t["platform"]): (t, h) for t, h in items
                if (t["platform"], t["post_id"], h) not in have}
        if not todo:
            continue
        for raw in client_for(alias).post_metrics(sorted({k[0] for k in todo})):
            hit = todo.get((str(raw.get("postId")), str(raw.get("platform"))))
            # 아직 동기화되지 않은 값은 적지 않고 다음 실행에서 다시 읽는다
            if not hit or raw.get("syncStatus") in ("pending", "unavailable"):
                continue
            t, hour = hit
            synced = _time(raw.get("lastSyncedAt"))
            if synced is None:
                log.warning("확인 필요: lastSyncedAt 없음 — 동기화 시점을 모른 채 저장 %s %sh", t["platform"], hour)
            elif synced < _time(t["published_at"]) + timedelta(hours=hour):
                out["held"] += 1                # 측정 시점 이전 값 — 다음 실행에서 다시 읽는다
                continue
            if write:
                store.add_metric(metric_row("feebiz", t["platform"], t["post_id"], hour, raw, t["published_at"], now))
            out["recorded"] += 1
    return out


def nuna_baseline(store: Any, client_for: Callable[[str], Any], now: datetime, write: bool) -> dict[str, int]:
    """NUNA 기존 게시물의 누적 성과를 읽어 source='nuna' 로 저장한다. 402 는 PlanError 로 즉시 중단."""
    log.info("[feebiz:metrics] v%s 시작 · nuna_baseline", VERSION)
    if write:
        store.list_metrics(["-"])              # 저장할 테이블이 있는지 먼저 확인
    out = {"targets": 0, "recorded": 0}
    groups: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for t in store.nuna_targets():
        groups.setdefault(t["key_alias"], {})[(str(t["zernio_post_id"]), t["platform"])] = t
        out["targets"] += 1
    for alias, items in sorted(groups.items()):
        for raw in client_for(alias).post_metrics(sorted({k[0] for k in items})):
            key = (str(raw.get("postId")), str(raw.get("platform")))
            if key not in items:
                continue
            if write:
                store.add_metric(metric_row("nuna", key[1], key[0], 0, raw, raw.get("publishedAt"), now), replace=True)
            out["recorded"] += 1
    return out
