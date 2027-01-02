"""feebiz/pipeline.py — 단계 진행 (DN2027_0156).

facts · guard · weekly · publish · metrics(collect, nuna_baseline). 각 함수는 종료코드를 돌려준다(0 정상, 1 확인 필요).
1 로 끝나면 GitHub 실행이 실패로 표시되어 기존 Watchdog 알림이 간다.
CANCELLED·PARTIAL·FAILED·UNKNOWN 에서 다시 보내는 코드는 없다.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from gen.nuna_weekly import secret_env

from . import VERSION as PKG_VERSION
from . import channels, config, facts, ledger, metrics, notify, render, runmode, topics, tts, validate, video
from .zernio_v2 import PostResult, ZernioError, ZernioV2

VERSION = "1.1.0"
log = logging.getLogger("feebiz.pipeline")


@dataclass
class Context:
    """외부 의존성 묶음 — 테스트는 가짜로 바꾼다."""

    mode: str
    now: Callable[[], datetime] = lambda: datetime.now(config.KST)
    out_root: Path = config.OUT_ROOT
    store: Any = None
    yahoo: Any = None
    tts_backend: Any = None
    zernio_factory: Callable[[str], Any] = ZernioV2
    notion: Callable[..., str] = notify.to_notion
    scheduled_run: bool = False
    run_info: Mapping[str, str] = field(default_factory=dict)
    _clients: dict[str, Any] = field(default_factory=dict)

    @property
    def writes(self) -> bool:
        return self.mode in (runmode.SHADOW, runmode.LIVE)

    def db(self) -> Any:
        if self.store is None:
            self.store = ledger.RestStore()
        return self.store

    def quotes(self) -> Any:
        if self.yahoo is None:
            self.yahoo = facts.YahooClient()
        return self.yahoo

    def client(self, alias: str) -> Any:
        if alias not in self._clients:
            self._clients[alias] = self.zernio_factory(alias)
        return self._clients[alias]


def _start(task: str, ctx: Context) -> None:
    runmode.require(task, ctx.mode)
    runmode.require_actions(ctx.mode)
    log.info("[feebiz:pipeline] v%s 시작 · %s · mode=%s", VERSION, task, ctx.mode)


def _week(ctx: Context, week: date | None) -> date:
    return week or topics.target_week_start(ctx.now())


def _dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _problem(text: str) -> None:
    notify.annotate("error", text)


# ── facts ─────────────────────────────────────────────────────────
def _recent(ctx: Context, week: date) -> list[str]:
    """최근 쓴 종목. dry_run 에서는 DB 를 읽지 못해도 계속한다."""
    try:
        pub = topics.publish_date(week, "fx_flip")
        return ctx.db().recent_symbols(pub, pub - timedelta(weeks=config.RECENT_SYMBOL_WEEKS))
    except (ledger.StoreError, secret_env.SecretMissingError) as e:
        if ctx.writes:
            raise
        log.warning("최근 종목 조회 생략(dry_run): %s", ledger.safe_error(e))
        return []


def run_facts(ctx: Context, week: date | None = None) -> int:
    _start("facts", ctx)
    week = _week(ctx, week)
    recent = _recent(ctx, week)
    status: dict[str, str] = {}
    if ctx.writes:
        for t in config.TOPICS:
            pub = topics.publish_date(week, t)
            ctx.db().create_episode({
                "episode_id": topics.episode_id(week, t), "week_start": week.isoformat(),
                "publish_date": pub.isoformat(), "topic": t, "mode": ctx.mode, "status": "PLANNED",
                "scheduled_for": topics.scheduled_for(pub).isoformat(), "version": PKG_VERSION})
        status = {e["topic"]: e["status"] for e in ctx.db().week_episodes(week)}
    code, results = 0, {}
    for t in config.TOPICS:
        eid = topics.episode_id(week, t)
        if ctx.writes and status.get(t) != "PLANNED":
            log.info("%s 이미 %s — 건너뜀", eid, status.get(t))
            continue
        try:
            f = facts.compute(t, ctx.quotes(), ctx.now(), recent) | {"episode_id": eid}
        except facts.FactsError as e:
            code = 1
            _problem(f"{eid} 계산 중단: {e}")
            if ctx.writes:
                ctx.db().note_episode(eid, str(e))
            continue
        skip = f.get("skip_reason")
        f["values"] = topics.display_values(f)
        results[t] = f
        log.info("%s %s %s", eid, f"SKIPPED({skip})" if skip else "FACTS_OK", json.dumps(f["values"], ensure_ascii=False))
        if ctx.writes:
            ctx.db().transition(eid, "PLANNED", "SKIPPED" if skip else "FACTS_OK",
                                {"facts_json": f, "last_error": skip})
    _dump(ctx.out_root / f"facts_{week.isoformat()}.json", {"week_start": week.isoformat(), "mode": ctx.mode,
                                                           "results": results})
    return code


# ── weekly ────────────────────────────────────────────────────────
def produce(ctx: Context, f: Mapping[str, Any], copy: Mapping[str, Any], backend: Any, store: Any,
            out: Path) -> dict[str, Any]:
    """음성·영상·표지·카드 파일을 만든다."""
    out.mkdir(parents=True, exist_ok=True)
    # 그림이 상자를 넘는 원고는 음성 비용을 쓰기 전에 걸러낸다
    cover, card = render.cover(f, copy), render.card(f, copy)
    for s in copy["scenes"]:
        render.scene(f, copy, s["id"])
    voice = tts.narrate(copy, f, backend, out, store)
    subs = tts.subtitles(copy, f, voice.seconds)
    files = {"video": out / "video.mp4", "cover": out / "cover.jpg", "card": out / "card.jpg"}
    video.compose(f, copy, subs, voice.path, files["video"])
    cover.img.save(files["cover"], quality=92)
    card.img.save(files["card"], quality=92)
    return {"files": files, "krw": voice.krw, "probe": video.probe(files["video"])}


def _weekly_dry(ctx: Context, week: date) -> int:
    raw = json.loads((config.FIXTURES / "sample_copies.json").read_text(encoding="utf-8"))
    all_texts, backend = [], ctx.tts_backend or tts.make_backend(True)
    for t in config.TOPICS:
        eid = topics.episode_id(week, t)
        f = facts.sample_facts(t) | {"episode_id": eid}
        copy = raw[t] | {"episode_id": eid}
        validate.check(f, copy)
        made = produce(ctx, f, copy, backend, None, ctx.out_root / eid)
        pub = topics.publish_date(week, t)
        all_texts += [{"episode_id": eid, "platform": p, **v} for p, v in channels.texts(f, copy, pub).items()]
        log.info("%s 더미 제작 %s", eid, json.dumps(made["probe"]))
    _dump(ctx.out_root / "copies.json", all_texts)
    log.info("dry_run 완료 — 영상 %d편, 문구 %d종", len(config.TOPICS), len(all_texts))
    return 0


def load_copy(store: Any, ep: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """DB 원고를 처음부터 다시 검사한다. (원고, '') 또는 (None, 이유)."""
    row = store.get_copy(ep["episode_id"])
    if row is None:
        return None, "원고 없음"
    if row.get("task_version") != config.TASK_VERSION:
        return None, f"TASK_VERSION 불일치: {row.get('task_version')}"
    copy = row.get("copy_json")
    errors = validate.validate(ep["facts_json"], copy)
    if not errors and validate.copy_sha256(copy) != row.get("copy_sha256"):
        errors = ["copy_sha256 불일치"]
    return (None, "원고 검사 실패: " + "; ".join(errors[:5])) if errors else (copy, "")


def _upload(ctx: Context, files: Mapping[str, Path], eid: str) -> dict[str, dict[str, str]]:
    """영상은 두 키에 각각 올린다 — 한쪽 게시물을 지워도 다른 쪽 파일이 사라지지 않게."""
    main, sub = ctx.client("main"), ctx.client("sub")
    return {"video": {"main": main.upload(files["video"], eid), "sub": sub.upload(files["video"], eid)},
            "cover": {"main": main.upload(files["cover"], eid)}, "card": {"main": main.upload(files["card"], eid)}}


def _render_one(ctx: Context, ep: dict[str, Any]) -> bool:
    store, eid = ctx.db(), ep["episode_id"]
    copy, why = load_copy(store, ep)
    if copy is None:
        _problem(f"{eid} NO_COPY: {why}")
        if ep["status"] == "FACTS_OK":
            store.transition(eid, "FACTS_OK", "NO_COPY", {"last_error": ledger.safe_error(why)})
        return False
    facts.check_fresh(ep["facts_json"], ctx.now())
    if ep["status"] == "FACTS_OK" and not store.transition(eid, "FACTS_OK", "COPY_OK"):
        raise ledger.StoreError("다른 실행이 처리 중")
    if ctx.tts_backend is None:
        ctx.tts_backend = tts.make_backend(False)
    made = produce(ctx, ep["facts_json"], copy, ctx.tts_backend, store, ctx.out_root / eid)
    media = _upload(ctx, made["files"], eid) | {
        "copy_sha256": validate.copy_sha256(copy), "facts_sha256": validate.copy_sha256(ep["facts_json"]),
        "krw": made["krw"]}
    if not store.transition(eid, "COPY_OK", "RENDERED", {"media_json": media, "last_error": None}):
        raise ledger.StoreError("RENDERED 기록 실패")
    return True


def _stage(ctx: Context, week: date) -> bool:
    """RENDERED 회차의 미리보기를 만들고 STAGED 로 바꾼다."""
    store = ctx.db()
    eps = [e for e in store.week_episodes(week) if e["status"] == "RENDERED"]
    if not eps:
        return True
    items = [{"episode_id": e["episode_id"], "facts": e["facts_json"], "media": e["media_json"],
              "scheduled_for": e["scheduled_for"], "krw": e["media_json"]["krw"],
              "copy": store.get_copy(e["episode_id"])["copy_json"]} for e in eps]
    rows = notify.preview(items, week)
    try:
        where = "Notion " + ctx.notion(rows, week)
    except (notify.NotifyError, secret_env.SecretMissingError) as e:
        if not notify.to_summary(rows, f"feebiz 미리보기 — {week.isoformat()} 주"):
            _problem(f"미리보기 작성 실패 — RENDERED 유지: {e}")
            return False
        notify.annotate("warning", f"Notion 미리보기 실패, GitHub 실행 요약에 표시함: {e}")
        where = "GitHub 실행 요약"
    for e in eps:
        store.transition(e["episode_id"], "RENDERED", "STAGED")
    log.info("미리보기 %s · %d회차 STAGED", where, len(eps))
    return True


def run_weekly(ctx: Context, week: date | None = None) -> int:
    _start("weekly", ctx)
    week = _week(ctx, week)
    if not ctx.writes:
        return _weekly_dry(ctx, week)
    eps = ctx.db().week_episodes(week)
    if not eps or any(e["status"] == "PLANNED" for e in eps):
        _problem(f"{week} 주 계산 결과가 없거나 미완료 — facts 단계를 먼저 확인")
        if not eps:
            return 1
    ok = all(e["status"] != "PLANNED" for e in eps)
    for ep in eps:
        if ep["status"] not in ("FACTS_OK", "COPY_OK"):
            continue
        try:
            ok &= _render_one(ctx, ep)
        except Exception as e:             # 한 회차의 실패가 나머지를 막지 않게 한다
            ok = False
            _problem(f"{ep['episode_id']} 제작 실패: {type(e).__name__}: {e}")
            ctx.db().note_episode(ep["episode_id"], f"{type(e).__name__}: {e}")
    return 0 if _stage(ctx, week) and ok else 1


# ── publish ───────────────────────────────────────────────────────
def _lead_ok(ctx: Context, when: datetime) -> bool:
    return when - ctx.now() >= timedelta(minutes=config.MIN_LEAD_MIN)


def _posts(ep: Mapping[str, Any], store: Any, account: Callable[[str], str]) -> dict[str, dict[str, Any]]:
    copy, why = load_copy(store, ep)
    if copy is None:
        raise channels.ChannelError(why)
    media = ep.get("media_json") or {}
    if media.get("copy_sha256") != validate.copy_sha256(copy):
        raise channels.ChannelError("미리보기 이후 원고가 바뀜")
    if media.get("facts_sha256") != validate.copy_sha256(ep["facts_json"]):
        raise channels.ChannelError("미리보기 이후 수치가 바뀜")
    when = datetime.fromisoformat(ep["scheduled_for"]).astimezone(config.KST)
    return {p: channels.build_post(p, ep["facts_json"], copy, media, when, account(p)) for p in config.PLATFORMS}


def _account(p: str) -> str:
    return secret_env.require(config.ACCOUNT_ENV[p])


def _recheck(ctx: Context, ep: Mapping[str, Any]) -> str:
    """수치 회차를 최신 시세로 다시 계산한다. 빈 문자열 = 그대로 발행해도 됨."""
    if ep["topic"] not in config.NUMBER_TOPICS:
        return ""
    try:
        return topics.still_true(ep["facts_json"], facts.recompute(ep["facts_json"], ctx.quotes(), ctx.now()))[1]
    except facts.FactsError as e:
        return f"재확인 불가: {e}"


def _publish_dry(ctx: Context, eps: list[dict[str, Any]]) -> int:
    """읽기와 사전 검사만 한다. DB 쓰기·예약 0건."""
    code = 0
    for alias in config.ZERNIO_KEY_ENV:
        try:
            http = ctx.client(alias).health_status()
        except ZernioError as e:
            http = str(e)
        log.info("계정 상태 조회 key=%s HTTP %s", alias, http)
        code |= http != 200
    for ep in eps:
        when = datetime.fromisoformat(ep["scheduled_for"])
        log.info("%s %s · 예약 %s · 요청 가능=%s", ep["episode_id"], ep["status"], when.astimezone(config.KST).isoformat(),
                 _lead_ok(ctx, when))
        if ep["status"] != "STAGED":
            continue
        why = _recheck(ctx, ep)
        log.info("  최신 시세 재확인 %s", why or "통과")
        if why:
            code = 1
            _problem(f"{ep['episode_id']} live 에서 예약되지 않을 회차: {why}")
        for p, body in _posts(ep, ctx.db(), _account).items():
            errors = ctx.client(config.KEY_ALIAS[p]).validate_post(body)
            log.info("  %s 사전 검사 %s", p, "통과" if not errors else errors)
            code |= bool(errors)
    return int(code)


def _send(ctx: Context, ep: Mapping[str, Any], platform: str, body: dict[str, Any], when: datetime) -> str:
    """채널 1개 예약. 요청은 최대 1건이며 결과 상태를 돌려준다."""
    store, eid = ctx.db(), ep["episode_id"]
    client = ctx.client(config.KEY_ALIAS[platform])
    try:
        errors = client.validate_post(body)
    except ZernioError as e:
        errors = [str(e)]
    if errors:                              # 아직 예약 요청을 보내지 않았으므로 확정 실패
        store.move_target(eid, platform, "PENDING", "FAILED", {"last_error": ledger.safe_error("; ".join(errors))})
        return "FAILED"
    if not _lead_ok(ctx, when):
        store.move_target(eid, platform, "PENDING", "EXPIRED", {"last_error": "요청 직전 남은 시간 부족"})
        return "EXPIRED"
    if not store.move_target(eid, platform, "PENDING", "REQUESTING"):
        return next(t["status"] for t in store.list_targets(eid) if t["platform"] == platform)
    res: PostResult = client.schedule(body, channels.idempotency_key(eid, platform))
    log.info("%s %s → %s post=%s", eid, platform, res.status, res.post_id)
    done = {"post_id": res.post_id, "last_error": ledger.safe_error(res.error) if res.error else None}
    try:
        store.move_target(eid, platform, "REQUESTING", res.status, done)
    except ledger.StoreError as e:          # 요청은 나갔다 — REQUESTING 으로 남기고 사람이 확인한다
        _problem(f"{eid} {platform} 결과 기록 실패(post={res.post_id}): {ledger.safe_error(e)}")
        return "UNKNOWN"
    return res.status


def final_status(states: list[str]) -> str:
    if any(s in ("UNKNOWN", "REQUESTING", "PENDING") for s in states):
        return "UNKNOWN"
    if len(set(states)) == 1:
        return states[0]
    return "PARTIAL" if "SCHEDULED" in states else "FAILED"


def run_publish(ctx: Context, week: date) -> int:
    _start("publish", ctx)
    store = ctx.db()
    eps = store.week_episodes(week)
    if not eps:
        _problem(f"{week} 주 회차 없음")
        return 1
    if ctx.mode != runmode.LIVE:
        return _publish_dry(ctx, eps)
    actor = runmode.require_owner_dispatch()
    for p in config.PLATFORMS:              # 키·계정이 하나라도 없으면 아무 요청도 보내지 않는다
        _account(p)
        ctx.client(config.KEY_ALIAS[p])
    code = 0
    for ep in eps:
        eid, when = ep["episode_id"], datetime.fromisoformat(ep["scheduled_for"])
        if ep["status"] != "STAGED":
            log.info("%s %s — 예약하지 않음", eid, ep["status"])
            if ep["status"] in ("APPROVED", "UNKNOWN", "PARTIAL", "FAILED"):
                code = 1
                _problem(f"{eid} {ep['status']} — 자동 재요청 없음, Zernio 화면에서 확인")
            continue
        if not _lead_ok(ctx, when):
            store.transition(eid, "STAGED", "EXPIRED", {"last_error": f"예약 시각까지 {config.MIN_LEAD_MIN}분 미만"})
            notify.annotate("warning", f"{eid} EXPIRED")
            continue
        try:
            posts = _posts(ep, store, _account)
        except (channels.ChannelError, KeyError, TypeError) as e:
            code = 1
            _problem(f"{eid} 요청 본문 작성 실패 — STAGED 유지: {e}")
            continue
        why = _recheck(ctx, ep)
        if why:
            code = 1
            store.note_episode(eid, why)
            _problem(f"{eid} 최신 시세와 맞지 않아 예약하지 않음 — STAGED 유지: {why}")
            continue
        # 승인 전에 채널 행을 만든다 — 승인 직후 guard 가 취소해도 보내지 않은 채널까지 막을 수 있다
        for p, body in posts.items():
            store.create_target({"episode_id": eid, "platform": p, "status": "PENDING",
                                 "idempotency_key": channels.idempotency_key(eid, p),
                                 "topic_tag": body["platforms"][0]["platformOptions"].get("topicTag")})
        if not store.transition(eid, "STAGED", "APPROVED", {
                "rechecked_at": ctx.now().isoformat() if ep["topic"] in config.NUMBER_TOPICS else None,
                "approved_at": ctx.now().isoformat(), "approved_by": actor,
                "approved_run_id": ctx.run_info.get("run_id"), "mode": ctx.mode}):
            log.info("%s 다른 실행이 먼저 승인함", eid)
            continue
        states = [_send(ctx, ep, p, body, when) for p, body in posts.items()]
        final = final_status(states)
        if not store.transition(eid, "APPROVED", final, {"last_error": None} if final == "SCHEDULED" else {
                "last_error": ", ".join(f"{p}={s}" for p, s in zip(posts, states, strict=True))}):
            code = 1
            _problem(f"{eid} 예약 도중 다른 실행이 상태를 바꿈 — Zernio 화면에서 확인")
        log.info("%s → %s", eid, final)
        if final not in ("SCHEDULED", "EXPIRED"):
            code = 1
            _problem(f"{eid} {final}: " + ", ".join(f"{p}={s}" for p, s in zip(posts, states, strict=True)))
    return code


LIVE_STATES = ("APPROVED", "SCHEDULED", "PARTIAL", "UNKNOWN")     # Zernio 에 예약이 남아 있을 수 있는 상태


# ── guard ─────────────────────────────────────────────────────────
def _cancel(ctx: Context, ep: Mapping[str, Any], why: str) -> None:
    store, eid, left = ctx.db(), ep["episode_id"], []
    early = not datetime.fromisoformat(ep["scheduled_for"]) - ctx.now() > timedelta(minutes=config.YT_EARLY_UPLOAD_MIN)
    for t in store.list_targets(eid):
        if t["status"] == "SCHEDULED" and t.get("post_id"):
            try:
                ctx.client(config.KEY_ALIAS[t["platform"]]).cancel(t["post_id"])
                store.move_target(eid, t["platform"], "SCHEDULED", "CANCELLED", {"last_error": ledger.safe_error(why)})
                if t["platform"] == "youtube" and early:
                    left.append("youtube: 이미 업로드됐을 수 있음 — 채널에서 영상 확인")
            except (ZernioError, ledger.StoreError) as e:
                left.append(f"{t['platform']}: {e}")
        elif t["status"] == "PENDING":          # 아직 보내지 않은 채널 — 진행 중인 발행이 집어 가지 못하게 막는다
            if not store.move_target(eid, t["platform"], "PENDING", "CANCELLED", {"last_error": ledger.safe_error(why)}):
                left.append(f"{t['platform']}: 처리 중")
        elif t["status"] in ("UNKNOWN", "REQUESTING", "SCHEDULED"):
            left.append(f"{t['platform']}: {t['status']}")
    if left:
        store.note_episode(eid, f"{why} · 취소 미확인 {left}")
        _problem(f"{eid} 취소 미완료 — Zernio 화면에서 직접 확인: {left}")
    else:
        store.transition(eid, ep["status"], "CANCELLED", {"last_error": ledger.safe_error(why)})
        _problem(f"{eid} 예약 취소: {why}")


def _missed(ctx: Context, now: datetime) -> int:
    """guard 가 예약 시각 뒤에 돌았다면, 당일 재확인 없이 나간 수치 회차를 알린다."""
    code = 0
    since = now - timedelta(hours=config.RECHECK_MISS_WINDOW_H)
    for ep in ctx.db().episodes_by_status((*LIVE_STATES, "PUBLISHED"), since.isoformat(), now.isoformat()):
        done = ep.get("rechecked_at")
        if ep["topic"] not in config.NUMBER_TOPICS or (
                done and datetime.fromisoformat(done).astimezone(config.KST).date().isoformat() >= ep["publish_date"]):
            continue
        code = 1
        _problem(f"{ep['episode_id']} 당일 재확인 없이 예약 시각이 지남 — 게시물의 수치를 직접 확인")
    return code


def run_guard(ctx: Context) -> int:
    """오늘 나갈 수치 회차를 최신 종가로 다시 계산한다. 틀려졌으면 취소하고 1 을 돌려준다(알림)."""
    _start("guard", ctx)
    now = ctx.now()
    act = ctx.writes or (ctx.scheduled_run and config.GUARD_CANCEL_ENABLED)
    day_end = now.astimezone(config.KST).replace(hour=23, minute=59, second=59, microsecond=0)
    code = _missed(ctx, now)
    eps = [e for e in ctx.db().episodes_by_status(LIVE_STATES, now.isoformat(), day_end.isoformat())
           if e["topic"] in config.NUMBER_TOPICS]
    if not eps:
        log.info("오늘 재확인할 예약 없음")
    for ep in eps:
        try:
            ok, why = topics.still_true(ep["facts_json"], facts.recompute(ep["facts_json"], ctx.quotes(), now))
        except facts.FactsError as e:
            code = 1
            _problem(f"{ep['episode_id']} 재확인 불가 — 예약 유지, 사람이 확인: {e}")
            continue
        log.info("%s 재확인 %s %s", ep["episode_id"], "유지" if ok else "불일치", why)
        if act:
            ctx.db().mark_rechecked(ep["episode_id"], now.isoformat())
        if ok:
            continue
        code = 1
        if act:
            _cancel(ctx, ep, why)
        else:
            _problem(f"{ep['episode_id']} 취소 대상(dry_run 이라 취소하지 않음): {why}")
    return code


# ── metrics ───────────────────────────────────────────────────────
def run_metrics(ctx: Context, task: str = "collect") -> int:
    _start("metrics", ctx)
    write = ctx.writes or (ctx.scheduled_run and config.METRICS_RECORD_ENABLED)
    fn = {"collect": metrics.collect, "nuna_baseline": metrics.nuna_baseline}[task]
    out = fn(ctx.db(), ctx.client, ctx.now(), write)
    log.info("%s 결과 %s · 기록=%s", task, json.dumps(out), write)
    return 1 if out.get("failed") else 0
