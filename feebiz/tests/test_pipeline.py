"""T-04, T-09~T-15 모드·제작·발행·재확인·비용."""
import json
from datetime import timedelta

import pytest

from feebiz import __main__ as cli
from feebiz import channels, config, ledger, notify, pipeline, runmode, topics, tts, validate
from feebiz.tests.conftest import WEEK, FakeZernio, Response, sample
from feebiz.zernio_v2 import PlanError, ZernioV2


# ── 모드 ──
@pytest.mark.parametrize("raw", [None, "", " ", "LIVE", "LIVE ", "live ", " live", "Live", "shadwo", "true", "false", "dry_run"])
def test_t04_mode_defaults_to_dry(raw):
    """T-04 빈 값·오타·'LIVE ' 는 모두 dry_run."""
    assert runmode.parse(raw) == "dry_run"


def test_t04_exact_values_and_live_gate(world):
    assert (runmode.parse("shadow"), runmode.parse("live")) == ("shadow", "live")
    for run in (pipeline.run_facts, pipeline.run_weekly, pipeline.run_guard, pipeline.run_metrics):
        with pytest.raises(runmode.ModeError):
            run(world.ctx("live"))


@pytest.mark.parametrize(("key", "value"), [("GITHUB_ACTOR", "other"), ("GITHUB_TRIGGERING_ACTOR", "other"),
                                            ("GITHUB_EVENT_NAME", "schedule"), ("GITHUB_REPOSITORY_OWNER", "")])
def test_live_requires_owner_dispatch(world, owner, monkeypatch, key, value):
    staged(world)
    monkeypatch.setenv(key, value)
    with pytest.raises(runmode.ModeError):
        pipeline.run_publish(world.ctx("live"), WEEK)
    assert world.z.posts == []


# ── 제작 ──
def staged(world):
    world.seed()
    assert pipeline.run_weekly(world.ctx(), WEEK) == 0
    assert world.status() == ["STAGED"] * 3


def test_shadow_produces_and_previews(world):
    staged(world)
    assert world.tts.calls == 3 and all(c["state"] == "charged" for c in world.store.costs)
    assert world.z.posts == [] and world.z.count("POST", "/media/uploads") == 12
    text = "\n".join(t for _, t in world.pages[0])
    for want in ("https://media.test/", "-14.3%", "2027-01-08", "음성 비용", "YouTube 쇼츠", "Threads", "#서학개미"):
        assert want in text
    assert "acct-" not in text and len(world.pages[0]) <= notify.MAX_BLOCKS
    assert pipeline.run_weekly(world.ctx(), WEEK) == 0      # 재실행해도 다시 만들지 않는다
    assert world.tts.calls == 3 and len(world.pages) == 1


def test_t09_no_copy(world):
    """T-09 원고가 없거나 회차가 다르면 NO_COPY, 유료 호출 0건."""
    world.seed()
    eids = [topics.episode_id(WEEK, t) for t in config.TOPICS]
    del world.store.copies[eids[0]]
    other = world.store.copies[eids[1]]["copy_json"] | {"episode_id": "feebiz-20270121-lev_gap"}
    world.store.copies[eids[1]].update(copy_json=other, copy_sha256=validate.copy_sha256(other))
    world.store.copies[eids[2]]["copy_sha256"] = "0" * 64
    assert pipeline.run_weekly(world.ctx(), WEEK) == 1
    assert world.status() == ["NO_COPY"] * 3
    assert world.tts.calls == 0 and world.store.costs == [] and world.z.calls == []


def test_old_task_version_rejected(world):
    world.seed()
    for c in world.store.copies.values():
        c["task_version"] = "0.9.0"
    assert pipeline.run_weekly(world.ctx(), WEEK) == 1
    assert world.tts.calls == 0


def test_no_facts_stops_weekly(world):
    assert pipeline.run_weekly(world.ctx(), WEEK) == 1
    assert world.tts.calls == 0


def test_notion_failure_falls_back_to_summary(world, monkeypatch, tmp_path):
    def broken(rows, week):
        raise notify.NotifyError("HTTP 404")
    world.seed()
    c = world.ctx()
    c.notion = broken
    assert pipeline.run_weekly(c, WEEK) == 1
    assert world.status() == ["RENDERED"] * 3
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "sum.md"))
    assert pipeline.run_weekly(c, WEEK) == 0
    assert world.status() == ["STAGED"] * 3 and world.tts.calls == 3
    assert "https://media.test/" in (tmp_path / "sum.md").read_text(encoding="utf-8")


# ── 비용 ──
@pytest.mark.parametrize("spent", [("other", 490.0), ("self", 40.0)])
def test_t15_budget_blocks_before_call(world, spent):
    """T-15 월·회차 상한은 추정액을 더해 호출 전에 막는다."""
    world.seed()
    eid = topics.episode_id(WEEK, "fx_flip")
    world.store.costs.append({"id": 1, "episode_id": eid if spent[0] == "self" else "x", "krw": spent[1], "state": "charged"})
    f, c = sample("fx_flip")
    with pytest.raises(ledger.BudgetExceeded):
        tts.narrate(c, f, world.tts, config.OUT_ROOT, world.store)
    assert world.tts.calls == 0


def test_ledger_failure_means_no_call(world, tmp_path, monkeypatch):
    def broken(row):
        raise ledger.StoreError("down")
    monkeypatch.setattr(world.store, "add_cost", broken)
    f, c = sample("fx_flip")
    with pytest.raises(ledger.StoreError):
        tts.narrate(c, f, world.tts, tmp_path, world.store)
    with pytest.raises(Exception, match="원장 없이"):
        tts.narrate(c, f, world.tts, tmp_path, None)
    assert world.tts.calls == 0


def test_failed_call_keeps_reservation(world, tmp_path, monkeypatch):
    def broken(*a):
        raise RuntimeError("boom")
    monkeypatch.setattr(world.tts, "synthesize", broken)
    f, c = sample("fx_flip")
    with pytest.raises(RuntimeError):
        tts.narrate(c, f, world.tts, tmp_path, world.store)
    assert world.store.spent_krw(f["episode_id"]) > 0
    assert ledger.tts_usd(0, 625) * 1335.4 == pytest.approx(15.02, abs=0.01)


# ── 발행 ──
def test_publish_schedules_twelve(world, owner):
    staged(world)
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 0
    assert world.status() == ["SCHEDULED"] * 3 and len(world.z.posts) == 12
    for body, key in world.z.posts:
        assert len(body["platforms"]) == 1 and "publishNow" not in body
        assert body["scheduledFor"].endswith("T21:10:00+09:00") and body["timezone"] == "Asia/Seoul"
        assert key.startswith("feebiz-")
    assert len({k for _, k in world.z.posts}) == 12
    assert world.store.episodes[topics.episode_id(WEEK, "fx_flip")]["approved_by"] == "the-owner"
    assert "acct-" not in json.dumps([*world.store.targets.values(), *world.store.episodes.values()], default=str)


def test_request_bodies_use_documented_fields(world, owner):
    staged(world)
    pipeline.run_publish(world.ctx("live"), WEEK)
    allowed = {"youtube": {"title", "visibility", "madeForKids", "containsSyntheticMedia", "categoryId", "tags"},
               "instagram": {"shareToFeed", "isAiGenerated", "thumbnailUrl"},
               "facebook": {"contentType", "title", "isAiGenerated"},
               "threads": {"topicTag", "firstComment", "isAiGenerated"}}
    for body, _ in world.z.posts:
        assert set(body) == {"content", "mediaItems", "platforms", "scheduledFor", "timezone"}
        p = body["platforms"][0]
        assert set(p["platformOptions"]) <= allowed[p["platform"]]
        assert body["mediaItems"][0]["type"] == ("image" if p["platform"] == "threads" else "video")
        ai = "containsSyntheticMedia" if p["platform"] == "youtube" else "isAiGenerated"
        assert p["platformOptions"][ai] is True


def test_t10_one_channel_403(world, owner):
    """T-10 한 채널 403 → 나머지 진행, PARTIAL."""
    staged(world)
    world.z.rules["instagram"] = (403, {"error": {"code": "account_not_enabled_for_posting", "message": "no"}})
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    assert world.status() == ["PARTIAL"] * 3 and len(world.z.posts) == 12
    assert sorted({t["status"] for t in world.store.targets.values()}) == ["FAILED", "SCHEDULED"]


@pytest.mark.parametrize("rule", [TimeoutError("t"), ConnectionError("c"), (503, {"error": {"code": "internal_error"}}),
                                  (202, {"id": "p"}), (201, {}), (409, {"error": {"code": "idempotency_conflict"}})])
def test_t11_ambiguous_is_unknown_without_retry(world, owner, rule):
    """T-11 시간 초과·5xx 는 UNKNOWN, 재요청 0건(재실행 포함)."""
    staged(world)
    world.z.rules["threads"] = rule
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    assert world.status() == ["UNKNOWN"] * 3 and len(world.z.posts) == 12
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    assert len(world.z.posts) == 12


@pytest.mark.parametrize("minutes", [19, -60])
def test_t12_late_approval(world, owner, minutes):
    """T-12 화요일이 지난 뒤 승인하면 화요일은 EXPIRED, 목·토만 예약."""
    staged(world)
    world.clock.now = topics.scheduled_for(WEEK + timedelta(days=1)) - timedelta(minutes=minutes)
    world.quotes.roll(WEEK)
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 0
    assert world.status() == ["EXPIRED", "SCHEDULED", "SCHEDULED"] and len(world.z.posts) == 8


def test_t12_lead_rechecked_before_each_request(world, owner):
    """T-12 처리 도중 시간이 지나면 남은 채널은 보내지 않는다."""
    staged(world)
    world.clock.now = topics.scheduled_for(WEEK + timedelta(days=1)) - timedelta(minutes=20)
    world.quotes.roll(WEEK)
    real = world.z.request

    def slow(method, url, **kw):
        if url.endswith("/posts"):
            world.clock.now += timedelta(minutes=1)
        return real(method, url, **kw)
    world.z.request = slow
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    states = [t["status"] for t in world.store.list_targets(topics.episode_id(WEEK, "fx_flip"))]
    assert sorted(states) == ["EXPIRED"] * 3 + ["SCHEDULED"]


def test_t14_rerun_sends_nothing(world, owner):
    """T-14 같은 주 재실행은 추가 요청 0건."""
    staged(world)
    pipeline.run_publish(world.ctx("live"), WEEK)
    before = list(world.z.calls)
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 0
    assert world.z.calls == before
    assert channels.idempotency_key("e", "threads") == channels.idempotency_key("e", "threads")


def test_stuck_approved_is_not_resent(world, owner):
    staged(world)
    for e in world.store.episodes.values():
        e["status"] = "APPROVED"
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    assert world.z.posts == []


def test_changed_copy_after_preview_is_blocked(world, owner):
    staged(world)
    row = world.store.copies[topics.episode_id(WEEK, "ant_talk")]
    row["copy_json"]["channels"]["threads"]["card"] = "바뀐 카드"
    row["copy_sha256"] = validate.copy_sha256(row["copy_json"])
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 1
    assert world.status() == ["SCHEDULED", "SCHEDULED", "STAGED"]


def test_publish_dry_run_is_read_only(world):
    staged(world)
    writes, uploads = world.store.writes, world.z.count("POST", "/media/uploads")
    assert pipeline.run_publish(world.ctx("dry_run"), WEEK) == 0
    assert world.store.writes == writes and world.z.posts == []
    assert world.z.count("POST", "/posts/validations") == 12 and world.z.count("POST", "/media/uploads") == uploads


def test_missing_account_sends_nothing(world, owner, monkeypatch):
    staged(world)
    monkeypatch.delenv("NUNA_FACEBOOK_ACCOUNT_ID")
    with pytest.raises(Exception, match="NUNA_FACEBOOK_ACCOUNT_ID"):
        pipeline.run_publish(world.ctx("live"), WEEK)
    assert world.z.posts == [] and world.status() == ["STAGED"] * 3


# ── 재확인 ──
def scheduled(world, monkeypatch, new):
    staged(world)
    assert pipeline.run_publish(world.ctx("live"), WEEK) == 0
    world.clock.now = topics.scheduled_for(WEEK + timedelta(days=1)).replace(hour=12, minute=17)
    monkeypatch.setattr(pipeline.facts, "recompute", lambda old, y, now: dict(old) | new)


@pytest.mark.parametrize("new", [{"r_usd": 1.0}, {"r_usd": -13.0, "r_krw": -14.3}])
def test_t13_guard_cancels(world, owner, monkeypatch, capsys, new):
    """T-13 부호가 바뀌거나 조건 밖이면 예약 취소 + 실패 종료(알림). dry_run 고정인 예약 실행에서도 동작."""
    scheduled(world, monkeypatch, new)
    assert pipeline.run_guard(world.ctx("dry_run", scheduled_run=True)) == 1
    assert world.status() == ["CANCELLED", "SCHEDULED", "SCHEDULED"] and len(world.z.deleted) == 4
    assert "::error::" in capsys.readouterr().out


def test_t13_guard_keeps_valid_and_manual_dry_run(world, owner, monkeypatch):
    scheduled(world, monkeypatch, {"r_usd": -8.0})
    assert pipeline.run_guard(world.ctx("dry_run", scheduled_run=True)) == 0
    monkeypatch.setattr(pipeline.facts, "recompute", lambda old, y, now: dict(old) | {"r_usd": 1.0})
    assert pipeline.run_guard(world.ctx("dry_run")) == 1      # 수동 dry_run 은 보고만
    assert world.z.deleted == [] and world.status()[0] == "SCHEDULED"


def test_guard_without_targets_does_nothing(world):
    assert pipeline.run_guard(world.ctx("dry_run", scheduled_run=True)) == 0
    assert world.z.calls == [] and world.store.writes == 0


def test_guard_unknown_channel_needs_human(world, owner, monkeypatch):
    world.z.rules["threads"] = TimeoutError("t")
    staged(world)
    pipeline.run_publish(world.ctx("live"), WEEK)
    world.clock.now = topics.scheduled_for(WEEK + timedelta(days=1)).replace(hour=12, minute=17)
    monkeypatch.setattr(pipeline.facts, "recompute", lambda old, y, now: dict(old) | {"r_usd": 1.0})
    assert pipeline.run_guard(world.ctx("dry_run", scheduled_run=True)) == 1
    e = world.store.episodes[topics.episode_id(WEEK, "fx_flip")]
    assert e["status"] == "UNKNOWN" and "threads" in e["last_error"] and len(world.z.deleted) == 3


# ── 성과 ──
def test_metrics_confirm_and_checkpoint(world, owner):
    staged(world)
    pipeline.run_publish(world.ctx("live"), WEEK)
    at = topics.scheduled_for(WEEK + timedelta(days=1))
    eid = topics.episode_id(WEEK, "fx_flip")
    for t in world.store.list_targets(eid):
        world.z.legs[t["post_id"]] = [{"platform": t["platform"], "status": "published", "publishedAt": at.isoformat(),
                                       "platformPostUrl": "https://x.test/1"}]
        world.z.metrics[t["post_id"]] = [{"postId": t["post_id"], "platform": t["platform"], "syncStatus": "synced",
                                          "metrics": {"views": 10, "saves": None, "likes": 0}}]
    world.clock.now = at + timedelta(hours=1)
    assert pipeline.run_metrics(world.ctx("dry_run", scheduled_run=True)) == 0
    assert world.status()[0] == "PUBLISHED" and world.store.metrics == {}
    world.clock.now = at + timedelta(hours=26)
    for _ in range(2):
        assert pipeline.run_metrics(world.ctx("dry_run", scheduled_run=True)) == 0
    rows = list(world.store.metrics.values())
    assert len(rows) == 4 and {r["checkpoint_h"] for r in rows} == {24}
    assert rows[0]["views"] == 10 and rows[0]["likes"] == 0 and rows[0]["saves"] is None and rows[0]["reach"] is None
    world.clock.now = at + timedelta(hours=72 + 13)           # 너무 늦은 측정은 72시간 값으로 적지 않는다
    world.z.legs.update({t["post_id"]: [] for t in world.store.targets.values() if t["episode_id"] != eid})
    pipeline.run_metrics(world.ctx("dry_run", scheduled_run=True))
    assert len(world.store.metrics) == 4


def test_nuna_baseline(world):
    world.store.nuna = [{"episode_id": "nuna-2026-W44", "platform": p, "key_alias": a, "zernio_post_id": i}
                        for p, a, i in (("instagram", "main", "m1"), ("threads", "main", "m1"), ("youtube", "sub", "s1"))]
    world.z.metrics = {"m1": [{"postId": "m1", "platform": p, "metrics": {"views": 5}} for p in ("instagram", "threads")],
                       "s1": [{"postId": "s1", "platform": "youtube", "metrics": {"views": None}}]}
    assert pipeline.run_metrics(world.ctx("dry_run"), "nuna_baseline") == 0
    assert world.store.metrics == {}
    assert pipeline.run_metrics(world.ctx("shadow"), "nuna_baseline") == 0
    assert len(world.store.metrics) == 3 and {k[0] for k in world.store.metrics} == {"nuna"}
    assert {p for _, p in world.z.calls} == {"/metrics/posts"}
    world.z.metrics, world.z.calls = (402, {"error": {"code": "analytics_addon_required", "message": "m"}}), []
    with pytest.raises(PlanError, match="402"):
        pipeline.run_metrics(world.ctx("shadow"), "nuna_baseline")
    assert len(world.z.calls) == 1


# ── 진입점·저장소 ──
class Rest:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def _call(self, method, path, params=None, body=None, prefer=None):
        self.calls.append((method, path, params, body, prefer))
        if self.error:
            raise ledger.StoreError(self.error)
        return self.reply


@pytest.mark.parametrize(("event", "want"), [("schedule", 0), ("workflow_dispatch", 1)])
def test_missing_table_exit_code(monkeypatch, capsys, event, want):
    """테이블이 없을 때 예약 실행은 경고 후 정상 종료."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setattr(ledger, "RestStore", lambda: real)
    real = object.__new__(_RestStore)
    real._rest = Rest(error='DB HTTP 404 GET feebiz_episodes: {"code":"PGRST205"}')
    assert cli.main(["metrics"]) == want and cli.main(["guard"]) == want
    assert "feebiz_001_tables.sql" in capsys.readouterr().out


_RestStore = ledger.RestStore


def test_cli_rejects_live_outside_publish(monkeypatch):
    monkeypatch.setenv("RUN_MODE", "live")
    assert cli.main(["weekly"]) == 2
    assert cli.main(["publish", "--week-start", "2027-01-12"]) == 2


def test_rest_store_conditions_and_allowlist():
    s = _RestStore(Rest(reply=[]))
    assert s.transition("e", "STAGED", "APPROVED") is False
    method, table, params, body, _ = s._rest.calls[0]
    assert (method, table, params["status"], body["status"]) == ("PATCH", "feebiz_episodes", "eq.STAGED", "APPROVED")
    for m, t in (("POST", "feebiz_copies"), ("PATCH", "nuna_publish_targets"), ("GET", "nuna_episodes")):
        with pytest.raises(ledger.StoreError):
            s._call(m, t)


def test_client_masks_and_guards(monkeypatch):
    z = FakeZernio()
    c = ZernioV2("main", session=z)
    with pytest.raises(Exception, match="예약 시각"):
        c.schedule({"publishNow": True, "scheduledFor": "x"}, "k")
    z.request = lambda *a, **k: Response(400, {"error": {"code": "x", "message": "bad fake-main-key-1"}})
    assert "fake-main-key-1" not in c.schedule({"scheduledFor": "x"}, "k").error


def test_notion_payload(monkeypatch):
    monkeypatch.setenv("NOTION_API_KEY", "ntn-fake-000")
    sent = {}

    class S:
        def post(self, url, headers, json, timeout):
            sent.update(url=url, json=json)
            return Response(200, {"id": "pg"})

    assert notify.to_notion([("h2", "제목"), ("p", "본문")], WEEK, S()) == "pg"
    assert sent["json"]["parent"]["page_id"] == notify.NOTION_OPS_PAGE_ID and len(sent["json"]["children"]) == 2
