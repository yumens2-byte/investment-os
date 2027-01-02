"""v1.1.0 회귀 시험 — 검증(R4)·리뷰(R6) 지적 A1~A16 과 방어 코드 생존 변형."""
import json
import re
from datetime import date, datetime, timedelta

import pytest
import yaml

from feebiz import __main__ as cli
from feebiz import config, facts, ledger, metrics, notify, pipeline, policy, runmode, topics, tts, validate
from feebiz.tests.conftest import WEEK, FakeQuotes, FakeZernio, Response, sample
from feebiz.zernio_v2 import PostResult, ZernioV2

TUE = topics.scheduled_for(WEEK + timedelta(days=1))
FX_ID, LEV_ID, TALK_ID = (topics.episode_id(WEEK, t) for t in config.TOPICS)
RealRestStore = ledger.RestStore


def staged(world):
    world.seed()
    assert pipeline.run_weekly(world.ctx(), WEEK) == 0


def live(world):
    return pipeline.run_publish(world.ctx("live"), WEEK)


def guard(world, **kw):
    return pipeline.run_guard(world.ctx("dry_run", **({"scheduled_run": True} | kw)))


def flip(world, day=date(2027, 1, 11)):
    """최신 종가에서 달러 수익률 부호를 바꾼다."""
    world.quotes.data["SOXL"][day] = 120.0
    world.quotes.data["SOXX"][day] = 104.6
    world.quotes.data[config.FX_SYMBOL][day] = 1335.4


# ── A1 ──
def test_a1_guard_cancels_interrupted_approval(world, owner):
    """예약 도중 끊긴 APPROVED 회차: 예약된 채널은 취소, 불분명한 채널은 직접 확인 오류."""
    staged(world)
    live(world)
    e = world.store.episodes[FX_ID]
    e["status"] = "APPROVED"
    world.store.targets[(FX_ID, "facebook")].update(status="REQUESTING", post_id=None)
    world.store.targets[(FX_ID, "threads")].update(status="PENDING", post_id=None)
    world.clock.now = TUE.replace(hour=12, minute=17)
    flip(world)
    assert guard(world) == 1
    states = {t["platform"]: t["status"] for t in world.store.list_targets(FX_ID)}
    assert states == {"youtube": "CANCELLED", "instagram": "CANCELLED", "facebook": "REQUESTING", "threads": "CANCELLED"}
    assert len(world.z.deleted) == 2 and e["status"] == "APPROVED" and "facebook" in e["last_error"]


def test_a1_metrics_reads_approved(world, owner):
    staged(world)
    live(world)
    world.store.episodes[FX_ID]["status"] = "APPROVED"
    for t in world.store.list_targets(FX_ID):
        world.z.legs[t["post_id"]] = [{"platform": t["platform"], "status": "published", "publishedAt": TUE.isoformat()}]
    world.clock.now = TUE + timedelta(hours=1)
    pipeline.run_metrics(world.ctx("dry_run", scheduled_run=True))
    assert {t["status"] for t in world.store.list_targets(FX_ID)} == {"PUBLISHED"}


# ── A2 ──
@pytest.mark.parametrize("when", ["sunday", "after_guard"])
def test_a2_publish_rechecks_before_approval(world, owner, capsys, when):
    staged(world)
    if when == "after_guard":
        world.clock.now = TUE.replace(hour=15)
        flip(world)
    else:
        world.quotes.data["SOXL"][world.quotes.asof] = 120.0      # 종가 정정
        world.quotes.data["SOXX"][world.quotes.asof] = 104.6
    assert live(world) == 1
    assert world.status() == ["STAGED", "STAGED", "SCHEDULED"]
    assert {b["platforms"][0]["platform"] for b, _ in world.z.posts} == set(config.PLATFORMS) and len(world.z.posts) == 4
    assert "부호 변경" in capsys.readouterr().out


def test_a2_quote_failure_blocks_only_number_topics(world, owner):
    staged(world)
    world.quotes.data[config.FX_SYMBOL] = facts.FactsError("down")
    assert live(world) == 1
    assert world.status() == ["STAGED", "STAGED", "SCHEDULED"]


def test_a2_same_basis_on_weekend_is_normal(world, owner):
    staged(world)
    assert live(world) == 0 and world.status() == ["SCHEDULED"] * 3


def test_a2_dry_run_reports_recheck(world, capsys):
    staged(world)
    world.quotes.data["SOXL"][world.quotes.asof] = 120.0
    writes = world.store.writes
    assert pipeline.run_publish(world.ctx("dry_run"), WEEK) == 1
    assert world.store.writes == writes and world.z.posts == [] and "부호 변경" in capsys.readouterr().out


# ── A3 ──
def test_a3_late_guard_alerts_then_recorded_guard_is_quiet(world, owner, capsys):
    staged(world)
    live(world)
    world.quotes.roll(WEEK)
    world.clock.now = TUE + timedelta(hours=4)
    assert guard(world) == 1                                   # 일요일 승인 때의 확인은 당일 재확인이 아니다
    assert "재확인 없이" in capsys.readouterr().out
    world.clock.now = TUE.replace(hour=12, minute=17)
    assert guard(world) == 0
    assert world.store.episodes[FX_ID]["rechecked_at"] == world.clock.now.isoformat()
    world.clock.now = TUE + timedelta(hours=4)
    assert guard(world) == 0
    world.clock.now = TUE + timedelta(hours=config.RECHECK_MISS_WINDOW_H + 1)
    world.store.episodes[FX_ID]["rechecked_at"] = None
    world.store.episodes[topics.episode_id(WEEK, "lev_gap")]["rechecked_at"] = world.clock.now.isoformat()
    assert guard(world) == 0                                   # 창이 지난 회차는 다시 알리지 않는다


def test_a3_manual_dry_guard_does_not_record(world, owner):
    staged(world)
    live(world)
    before = world.store.episodes[FX_ID]["rechecked_at"]
    world.quotes.roll(WEEK)
    world.clock.now = TUE.replace(hour=12, minute=17)
    assert guard(world, scheduled_run=False) == 0
    assert world.store.episodes[FX_ID]["rechecked_at"] == before


def test_a3_same_day_approval_counts_as_recheck(world, owner):
    staged(world)
    world.quotes.roll(WEEK)
    world.clock.now = TUE.replace(hour=15)
    assert live(world) == 0
    world.clock.now = TUE + timedelta(hours=1)
    assert guard(world) == 0


def test_a3_sql_has_column():
    assert re.search(r"rechecked_at\s+TIMESTAMPTZ", (config.PKG_DIR / "sql/feebiz_001_tables.sql").read_text(encoding="utf-8"))


# ── A4 ──
def _old(asof):
    f, _ = sample("fx_flip", asof=asof)
    return f


@pytest.mark.parametrize("symbol", ["SOXL", config.FX_SYMBOL, None])
def test_a4_missing_session_is_error(world, symbol):
    """월요일이 거래일인데 주가·환율 중 하나라도 없으면 재확인 실패."""
    if symbol:
        world.quotes.data[symbol][date(2027, 1, 11)] = world.quotes.data[symbol][world.quotes.asof]
    f, _ = sample("fx_flip")
    with pytest.raises(facts.FactsError, match="2027-01-11"):
        facts.recompute(f, world.quotes, TUE.replace(hour=12))


def test_a4_weekend_keeps_basis(world, caplog):
    """일요일 승인 — 새 거래일이 없으므로 정상. 토요일 날짜의 환율 봉은 무시."""
    for t in ("fx_flip", "lev_gap"):
        f, _ = sample(t)
        world.quotes.data[config.FX_SYMBOL][date(2027, 1, 9)] = 1300.0
        assert facts.recompute(f, world.quotes, TUE - timedelta(days=2))["asof"] == f["asof"]
    assert "새 거래일 없음" in caplog.text


@pytest.mark.parametrize("asof,holiday,now", [
    ("2026-12-31", "2027-01-01", "2027-01-03T21:30:00+09:00"),     # 금요일 휴장 주의 일요일 승인
    ("2027-01-15", "2027-01-18", "2027-01-19T12:17:00+09:00"),     # 월요일 휴장 다음 날 재확인
])
def test_a4_us_holiday_with_new_fx_bar_is_normal(asof, holiday, now):
    """미국만 휴장해 환율 봉만 새로 생긴 날은 오류가 아니다."""
    q = FakeQuotes(asof=date.fromisoformat(asof))
    q.data[config.FX_SYMBOL][date.fromisoformat(holiday)] = 1300.0
    assert facts.recompute(_old(asof), q, datetime.fromisoformat(now))["asof"] == asof


def test_a4_basis_must_not_go_back(world):
    f, _ = sample("fx_flip", asof="2027-01-11")
    with pytest.raises(facts.FactsError, match="이전"):
        facts.recompute(f, world.quotes, TUE.replace(hour=12))


# ── A5 ──
@pytest.mark.parametrize("failure", [408, 429, 500, 503, "timeout", "connect"])
def test_a5_gemini_is_called_once(monkeypatch, tmp_path, failure):
    """실제 SDK + 가짜 전송 계층: 실패해도 요청은 1건."""
    import httpx
    monkeypatch.setenv("GEMINI_API_SUB_PAY_KEY", "fake-gemini-key-0")
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if failure == "timeout":
            raise httpx.ReadTimeout("t", request=request)
        if failure == "connect":
            raise httpx.ConnectError("c", request=request)
        return httpx.Response(failure, json={"error": {"message": "x"}})
    backend = tts.make_backend(False, httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(tts.TTSError):
        backend.synthesize("안녕하세요", "Kore", "차분", tmp_path / "a.wav")
    assert len(calls) == 1


# ── A6 ──
def test_a6_media_keys_are_scoped(monkeypatch, tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(b"x")
    seen = []

    class Z(FakeZernio):
        def request(self, method, url, headers=None, **kw):
            if url.endswith("/media/uploads"):
                seen.append(headers["Idempotency-Key"])
            return super().request(method, url, headers=headers, **kw)

    def up(alias="main", eid="e1", run="1", attempt="1"):
        monkeypatch.setenv("GITHUB_RUN_ID", run)
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
        ZernioV2(alias, session=Z()).upload(p, eid)
    up()
    up()
    assert seen[0] == seen[1]
    for kw in ({"alias": "sub"}, {"eid": "e2"}, {"run": "2"}, {"attempt": "2"}):
        up(**kw)
    monkeypatch.delenv("GITHUB_RUN_ID")
    ZernioV2("main", session=Z()).upload(p, "e1")
    assert len(set(seen)) == 6 and all(len(k) <= 255 for k in seen)


# ── A7 ──
def test_a7_supabase_host_is_masked(monkeypatch, capsys):
    host = "abcdefghijklmnop.supabase.co"
    monkeypatch.setenv("SUPABASE_URL", f"https://{host}")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_fake_value_1")

    class Dead:
        def request(self, *a, **k):
            raise ConnectionError(f"HTTPSConnectionPool(host='{host}', port=443): Max retries exceeded")
    monkeypatch.setattr("requests.Session", Dead)
    with pytest.raises(ledger.StoreError) as e:
        ledger.RestStore().week_episodes(WEEK)
    assert host not in str(e.value)
    assert cli.main(["guard"]) == 1
    out = capsys.readouterr()
    assert host not in out.out + out.err and "::error::" in out.out


# ── A8 ──
@pytest.mark.parametrize("text", [
    "살 때", "살 때입니다", "지금이 팔 때", "사면 됩니다", "사면 돼요", "매수 적기", "매도 적기", "투자 적기", "계속 오릅니다", "계속 오른다",
    "곧 반등", "곧 반등합니다", "내일 오릅니다", "수익 확정", "확정 수익", "매수·매도 타이밍", "매수 포인트", "사는 타이밍", "파는 시점", "진입 타이밍"])
def test_a8_forbidden(text):
    assert policy.find_forbidden(text), text


@pytest.mark.parametrize("text", [
    "세 살 때", "열 살 때부터", "회사면 됩니다", "환율이 계속 움직였다", "더 벌어질 수 있습니다", "다시 오르내렸다", "수익률 확인",
    "매일 3배를 맞추는 상품", "하루 수익률의 3배", "또 떨어졌다", "사면초가"])
def test_a8_forbidden_false_positive(text):
    assert policy.find_forbidden(text) == [], text


@pytest.mark.parametrize("text", ["t.me/abc", "bit.ly/abc", "여기 open.kakao.com/o/x", "example.org", "my-site.shop/a", "투자방.com", "ｔ.me/abc"])
def test_a8_links(text):
    assert policy.find_links(text), text


@pytest.mark.parametrize("text", ["S&P 지수", "3.5% 입니다", "1,439.0원", "끝났습니다.SOXL", "U.S. 시장", "기준일 2026-12-24.", "매수/매도"])
def test_a8_links_false_positive(text):
    assert policy.find_links(text) == [], text


WORD_NUMBERS = ["반토막 났다", "반 토막", "세 배로 벌었다", "천만원 잃었다", "천만 원 잃었다", "마이너스 칠점칠", "열네 퍼센트", "손실 이십만원", "수백만원 손실",
                "일억 원 벌었다", "열 배 수익", "칠점칠 하락", "스물세 프로", "원금의 절반을 잃었다"]


@pytest.mark.parametrize("topic", config.TOPICS)
@pytest.mark.parametrize("text", WORD_NUMBERS)
def test_a8_word_numbers(topic, text):
    assert validate.raw_numbers(text, topic), text


@pytest.mark.parametrize("topic", config.TOPICS)
@pytest.mark.parametrize("text", ["3배 레버리지", "3배 상품", "세 배 레버리지 ETF", "이점이 있다", "시점이 다르다", "마이너스일 때", "구원 투수", "두 배우", "만원화",
                                  "조원들", "하나만 기억하세요", "절반만 맞다", "프로그램", "배당 미반영", "이 배당", "백 번 봐도"])
def test_a8_word_numbers_false_positive(topic, text):
    assert validate.raw_numbers(text, topic) == [], text


def test_a8_leverage_description_and_claim():
    assert validate.raw_numbers("매일 3배를 맞춘다", "lev_gap") == []
    assert validate.raw_numbers("3배로 벌었다", "lev_gap") and validate.raw_numbers("세 배로 벌었다", "lev_gap")


# ── A9 ──
def edit_screen(topic, text, **over):
    f, c = sample(topic, **over)
    c["scenes"][4]["screen"] = text
    return validate.validate(f, c), validate.warnings(f, c)


def test_a9a_period_words():
    f, c = sample("fx_flip", period_label="최근 1년", period_kind="1y")
    assert any("기간" in e for e in validate.validate(f, c))           # 샘플의 '연초부터'
    c["channels"]["threads"]["text"] = c["channels"]["threads"]["text"].replace("연초부터", "그때부터 계속")
    assert validate.validate(f, c) == []
    for bad in ("최근 일 년 성적", "지난 한 해 동안", "일 년 전부터"):
        assert any("기간" in e for e in edit_screen("fx_flip", bad)[0]), bad
    for bad in ("올해 들어", "올 들어", "연초 이후"):
        assert any("기간" in e for e in edit_screen("fx_flip", bad, period_label="최근 1년", period_kind="1y")[0]), bad


@pytest.mark.parametrize("bad", ["달러로 {R_KRW}", "달러 수익률 {R_KRW}", "달러로는 {R_KRW}", "원화로 {R_USD}", "원화 기준 {R_USD}", "달러론 {R_KRW}"])
def test_a9b_swapped_currency(bad):
    assert any("통화" in e for e in edit_screen("fx_flip", bad)[0])


@pytest.mark.parametrize("ok", ["달러 {R_USD}, 원화 {R_KRW}", "원화로는 {R_KRW}", "달러 대신 원화로 {R_KRW}"])
def test_a9b_right_currency(ok):
    assert edit_screen("fx_flip", ok) == ([], [])


@pytest.mark.parametrize(("text", "usd", "krw"), [
    ("달러로는 벌었다", -7.7, -14.3), ("원화로 잃었다", 31.1, 21.7), ("달러로는 손실, 원화로는 수익", 5.0, -3.0),
    ("달러로 잃고 원화로 벌었다", 5.0, -3.0), ("{R_KRW} 손실을 봤다", 9.0, 2.0), ("달러 손실 {R_USD}", 9.0, 2.0)])
def test_a9c_contradicting_direction(text, usd, krw):
    assert any("방향" in e for e in edit_screen("fx_flip", text, r_usd=usd, r_krw=krw)[0])


@pytest.mark.parametrize(("text", "usd", "krw"), [
    ("달러로 벌었는데 원화로 잃었다", 5.0, -3.0), ("달러로 벌고 원화로 잃었다", 5.0, -3.0), ("원화 수익률은 다르다", -5.0, -9.0),
    ("달러로는 수익, 원화로는 손실", 5.0, -3.0), ("차이가 벌어졌다", -5.0, -9.0)])
def test_a9c_consistent_direction(text, usd, krw):
    assert not any("방향" in e for e in edit_screen("fx_flip", text, r_usd=usd, r_krw=krw)[0])


@pytest.mark.parametrize("text", ["원화 수익이 사라졌다", "달러로 벌었다면?", "원화로 잃지 않았다"])
def test_a9c_ambiguous_is_warning(text):
    usd, krw = (-5.0, 9.0) if "잃지" in text else (-5.0, -9.0)
    errors, warns = edit_screen("fx_flip", text, r_usd=usd, r_krw=krw)
    assert not any("방향" in e for e in errors) and any("방향" in w for w in warns)


def test_a9d_gap_direction():
    f, c = sample("lev_gap")
    assert f["gap_direction"] == "below" and topics.display_values(f)["GAP_DIR"] == "낮음"
    assert validate.validate(f, c) == []
    up = f | {"r_lev": 40.0, "gap_direction": "above"}
    assert topics.display_values(up)["GAP_DIR"] == "높음"
    assert any("깎" in e for e in validate.validate(up, c))
    for bad in ("결국 손해", "수익이 줄어든다"):
        assert any("방향" in e for e in edit_screen("lev_gap", bad, r_lev=40.0, gap_direction="above")[0]), bad


def test_a9_warning_reaches_preview(world):
    world.seed()
    row = world.store.copies[FX_ID]
    row["copy_json"]["scenes"][4]["screen"] = "원화 수익이 사라졌다면?"
    row["copy_sha256"] = validate.copy_sha256(row["copy_json"])
    assert pipeline.run_weekly(world.ctx(), WEEK) == 0
    assert any("확인 필요" in t and "방향" in t for _, t in world.pages[0])


# ── A10 ──
def test_a10_changed_facts_are_blocked(world, owner):
    staged(world)
    assert len(world.store.episodes[FX_ID]["media_json"]["facts_sha256"]) == 64
    world.store.episodes[FX_ID]["facts_json"]["r_usd"] = -7.8
    assert live(world) == 1
    assert world.status() == ["STAGED", "SCHEDULED", "SCHEDULED"]


# ── A11·A12 ──
class Script(FakeZernio):
    """경로별 응답을 순서대로 돌려준다."""

    def __init__(self, path, replies):
        super().__init__()
        self.path, self.replies = path, list(replies)

    def request(self, method, url, **kw):
        if url.endswith(self.path) and self.replies:
            self.calls.append((method, self.path))
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return Response(*r)
        return super().request(method, url, **kw)


@pytest.mark.parametrize("bad", [(429, {}), (503, {}), ConnectionError("c")])
def test_a11_validation_retries_twice(bad):
    z, waits = Script("/posts/validations", [bad, bad]), []
    assert ZernioV2("main", session=z, sleep=waits.append).validate_post({}) == []
    assert z.count("POST", "/posts/validations") == 3 and len(waits) == 2
    z = Script("/posts/validations", [bad] * 9)
    with pytest.raises(Exception, match="POST posts"):
        ZernioV2("main", session=z, sleep=waits.append).validate_post({})
    assert z.count("POST", "/posts/validations") == 3


def test_a11_clear_rejection_and_post_are_not_retried():
    z = Script("/posts/validations", [(404, {"error": {"code": "account_not_found"}})] * 3)
    with pytest.raises(Exception, match="404"):
        ZernioV2("main", session=z, sleep=lambda s: None).validate_post({})
    assert z.count("POST", "/posts/validations") == 1
    z = Script("/posts", [(503, {})] * 3)
    assert ZernioV2("main", session=z, sleep=lambda s: None).schedule({"scheduledFor": "x"}, "k").status == "UNKNOWN"
    assert z.count("POST", "/posts") == 1


@pytest.mark.parametrize(("status", "code", "want"), [
    (409, "duplicate_content", "FAILED"), (409, "account_parked", "FAILED"), (409, "idempotency_conflict", "UNKNOWN"),
    (409, "platform_api_error", "UNKNOWN"), (409, None, "UNKNOWN"), (408, "x", "UNKNOWN"), (422, "x", "FAILED"), (400, None, "FAILED")])
def test_a12_conflict_codes(status, code, want):
    z = Script("/posts", [(status, {"error": {"code": code}} if code else {})])
    assert ZernioV2("main", session=z).schedule({"scheduledFor": "x"}, "k").status == want


def test_201_with_failed_leg_is_failed():
    for body in ({"id": "p", "status": "failed"}, {"id": "p", "platforms": [{"platform": "threads", "status": "failed"}]}):
        r = ZernioV2("main", session=Script("/posts", [(201, body)])).schedule({"scheduledFor": "x"}, "k")
        assert (r.status, r.post_id) == ("FAILED", "p")


# ── A13 ──
def test_a13_weekly_artifact_only_in_dry_run():
    job = yaml.safe_load((config.PKG_DIR.parent / ".github/workflows/feebiz_weekly.yml").read_text(encoding="utf-8"))["jobs"]["weekly"]
    up = next(s for s in job["steps"] if "upload-artifact" in s.get("uses", ""))
    assert "env.RUN_MODE == 'dry_run'" in up["if"]
    assert job["env"]["RUN_MODE"] == "${{ github.event_name == 'workflow_dispatch' && inputs.mode || 'dry_run' }}"
    assert all("RUN_MODE" not in s.get("env", {}) for s in job["steps"])


def test_a13_facts_artifact_has_only_public_values(world, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.facts, "compute", lambda t, *a: {k: v for k, v in sample(t)[0].items() if k != "episode_id"})
    assert pipeline.run_facts(world.ctx(), WEEK) == 0
    data = json.loads((tmp_path / f"facts_{WEEK}.json").read_text(encoding="utf-8"))
    assert set(data) == {"week_start", "mode", "results"}
    keys = {k for r in data["results"].values() for k in r}
    assert keys <= {"schema", "topic", "symbol", "period_kind", "period_label", "base_date", "asof", "usdkrw", "source",
                    "dividend_included", "sample", "r_usd", "r_krw", "fx_start", "fx_end", "base_symbol", "r_lev", "r_base",
                    "gap_direction", "episode_id", "values", "skip_reason"}


# ── A14 ──
@pytest.mark.parametrize(("synced", "recorded"), [(23, 0), (24, 1), (None, 1)])
def test_a14_stale_snapshot_is_held(world, owner, caplog, synced, recorded):
    staged(world)
    live(world)
    t = world.store.targets[(FX_ID, "youtube")]
    t.update(status="PUBLISHED", published_at=TUE.isoformat())
    for p in ("instagram", "facebook", "threads"):
        world.store.targets[(FX_ID, p)]["status"] = "FAILED"
    row = {"postId": t["post_id"], "platform": "youtube", "metrics": {"views": 1}}
    if synced:
        row["lastSyncedAt"] = (TUE + timedelta(hours=synced)).isoformat()
    world.z.metrics[t["post_id"]] = [row]
    world.clock.now = TUE + timedelta(hours=26)
    out = metrics.collect(world.store, world.ctx().client, world.clock.now, True)
    assert len(world.store.metrics) == recorded and out["held"] == 1 - recorded
    assert ("확인 필요" in caplog.text) == (synced is None)


# ── A15·A16 ──
def test_a15_instagram_call_to_action():
    for t in config.TOPICS:
        f, c = sample(t)
        assert config.IG_CTA[t] in c["channels"]["instagram"]["caption"]
        c["channels"]["instagram"]["caption"] = c["channels"]["instagram"]["caption"].replace(config.IG_CTA[t], "저장")
        assert any("행동 유도" in e for e in validate.validate(f, c))
    assert "환전" not in config.IG_CTA["lev_gap"] + config.IG_CTA["ant_talk"]


@pytest.mark.parametrize("value", [None, "", "false", "TRUE"])
def test_a16_writes_only_on_actions(world, owner, monkeypatch, value):
    staged(world)
    monkeypatch.delenv("GITHUB_ACTIONS") if value is None else monkeypatch.setenv("GITHUB_ACTIONS", value)
    before = world.store.writes
    for run in (lambda: live(world), lambda: pipeline.run_weekly(world.ctx(), WEEK), lambda: pipeline.run_guard(world.ctx())):
        with pytest.raises(runmode.ModeError, match="Actions"):
            run()
    assert pipeline.run_publish(world.ctx("dry_run"), WEEK) == 0
    assert world.store.writes == before


def test_versions():
    for p in config.PKG_DIR.glob("*.py"):
        assert 'VERSION = "1.1.0"' in p.read_text(encoding="utf-8"), p.name
    assert config.TASK_VERSION == "1.1.0"


# ── 방어 코드 생존 변형 ──
class Rest:
    def __init__(self, reply=None):
        self.reply, self.calls = reply, []

    def _call(self, method, path, params=None, body=None, prefer=None):
        self.calls.append((method, path, params, body, prefer))
        return self.reply


def rest(reply=None):
    s = RealRestStore(Rest(reply))
    return s, s._rest.calls


def test_move_target_is_conditional():
    s, calls = rest([])
    assert s.move_target("e", "threads", "PENDING", "REQUESTING") is False
    assert calls[0][2] == {"episode_id": "eq.e", "platform": "eq.threads", "status": "eq.PENDING"}


def test_settle_only_reserved_rows():
    s, calls = rest([])
    assert s.settle_cost(3, {"krw": 1}) is False
    assert calls[0][2] == {"id": "eq.3", "state": "eq.reserved"}


def test_spent_filters_and_row_limit():
    s, calls = rest([{"krw": "3.5"}, {"krw": 1}])
    assert s.spent_krw() == 4.5 and s.spent_krw("e") == 4.5
    month, episode = calls[0][2], calls[1][2]
    start = datetime.now(config.KST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    assert month["created_at"] == f"gte.{start.isoformat()}" and "episode_id" not in month
    assert episode["episode_id"] == "eq.e" and "created_at" not in episode
    with pytest.raises(ledger.StoreError, match="너무 많아"):
        rest([{"krw": 0}] * 1000)[0].spent_krw()


def test_lost_approval_race_sends_nothing(world, owner, monkeypatch):
    staged(world)
    real = world.store.transition
    monkeypatch.setattr(world.store, "transition",
                        lambda e, a, b, f=None: False if b == "APPROVED" else real(e, a, b, f))
    live(world)
    assert world.z.posts == [] and {t["status"] for t in world.store.targets.values()} == {"PENDING"}


def test_lost_channel_claim_sends_nothing(world, owner, monkeypatch):
    staged(world)
    real = world.store.move_target
    monkeypatch.setattr(world.store, "move_target",
                        lambda e, p, a, b, f=None: False if b == "REQUESTING" else real(e, p, a, b, f))
    assert live(world) == 1
    assert world.z.posts == [] and "SCHEDULED" not in world.status()


def test_result_write_failure_is_unknown(world, owner, monkeypatch):
    staged(world)
    real = world.store.move_target

    def broken(e, p, a, b, f=None):
        if a == "REQUESTING" and p == "threads":
            raise ledger.StoreError("down")
        return real(e, p, a, b, f)
    monkeypatch.setattr(world.store, "move_target", broken)
    assert live(world) == 1
    assert world.status() == ["UNKNOWN"] * 3 and len(world.z.posts) == 12
    assert world.store.targets[(FX_ID, "threads")]["status"] == "REQUESTING"


@pytest.mark.parametrize("rate", [1.3, 699.0, 2501.0, 13354.0])
def test_fx_outlier_stops(world, rate):
    f, _ = sample("fx_flip")
    world.quotes.data[config.FX_SYMBOL][world.quotes.asof] = rate
    world.quotes.roll(WEEK)
    with pytest.raises(facts.FactsError, match="이상값"):
        facts.recompute(f, world.quotes, TUE.replace(hour=12))


@pytest.mark.parametrize("gone", ["base", "asof", "all"])
def test_t02_missing_stock_price(world, gone):
    """T-02 주가가 비면 계산하지 않는다."""
    f, _ = sample("fx_flip")
    d = world.quotes.data["SOXL"]
    for k in {"base": [date(2025, 12, 31)], "asof": [world.quotes.asof], "all": list(d)}[gone]:
        del d[k]
    with pytest.raises(facts.FactsError):
        facts.recompute(f, world.quotes, TUE.replace(hour=12))
    with pytest.raises(facts.FactsError):
        facts.compute("fx_flip", _Only(world.quotes), TUE.replace(hour=12))


class _Only:
    """SOXL 외 종목은 수집 실패."""

    def __init__(self, inner):
        self.inner = inner

    def bars(self, s):
        if s not in ("SOXL", config.FX_SYMBOL):
            raise facts.FactsError("없음")
        return self.inner.bars(s)


def test_post_result_shape():
    assert PostResult("UNKNOWN").post_id is None and notify.MAX_BLOCKS == 100


def test_t02_no_common_date_has_no_basis(world):
    """T-02 주가와 환율에 같은 날짜가 없으면 기준일을 정하지 않는다."""
    fx = world.quotes.data[config.FX_SYMBOL]
    for stock in ({}, {date(2027, 1, 7): 1.0}):
        with pytest.raises(facts.FactsError, match="함께 있는 날짜"):
            facts.pick_asof(stock, fx, TUE.replace(hour=12))


# ── 차분 리뷰(N1~N6) ──
def test_n1_skipped_guard_is_reported_by_next_guard(world, owner, capsys):
    """화요일 guard 가 아예 돌지 않아도 목요일 guard 가 알린다."""
    staged(world)
    live(world)
    for d in range(3):
        world.quotes.roll(WEEK + timedelta(days=d))
    world.clock.now = (TUE + timedelta(days=2)).replace(hour=12, minute=17)
    assert guard(world) == 1
    assert f"{FX_ID} 당일 재확인 없이" in capsys.readouterr().out


def test_n2_old_close_is_not_enough(world):
    """목요일 재확인에서 월요일 종가까지만 있으면 통과시키지 않는다."""
    world.quotes.roll(WEEK)
    f, _ = sample("fx_flip")
    with pytest.raises(facts.FactsError, match="2027-01-13"):
        facts.recompute(f, world.quotes, TUE.replace(hour=12) + timedelta(days=2))


def test_n3_cancel_right_after_approval_sends_nothing(world, owner):
    """승인 직후 guard 가 취소하면 어떤 채널도 보내지 않는다."""
    staged(world)
    real, fired = world.store.transition, []

    def racing(eid, expect, new, fields=None):
        ok = real(eid, expect, new, fields) if fields is not None else real(eid, expect, new)
        if new == "APPROVED" and eid == FX_ID and not fired:
            fired.append(1)
            pipeline._cancel(world.ctx("live"), world.store.episodes[eid] | {"status": "APPROVED"}, "경합")
        return ok
    world.store.transition = racing
    assert live(world) == 1
    assert {t["status"] for t in world.store.list_targets(FX_ID)} == {"CANCELLED"}
    assert len(world.z.posts) == 8


def test_n4_late_cancel_flags_youtube(world, owner, capsys):
    """예약 15분 전부터는 YouTube 영상이 남을 수 있어 사람에게 확인시킨다."""
    staged(world)
    live(world)
    world.quotes.roll(WEEK)
    world.quotes.data["SOXL"][WEEK] = 140.0
    world.clock.now = TUE - timedelta(minutes=10)
    assert guard(world) == 1
    assert "영상 확인" in capsys.readouterr().out
    assert world.store.episodes[FX_ID]["status"] == "SCHEDULED"


@pytest.mark.parametrize("text", ["원화 강세로 잃었습니다", "원화가 약해져 손실 중입니다"])
def test_n5_fx_talk_is_warning(text):
    f, _ = sample("fx_flip")
    err, warn = validate._meaning(f | {"r_usd": -7.7, "r_krw": 3.0}, "x", text)
    assert not err and warn


@pytest.mark.parametrize("text", ["원화 가치로는 수익을 냈습니다", "원화 강세로 벌었습니다"])
def test_n5_fx_talk_gain_is_warned(text):
    f, _ = sample("fx_flip")
    assert validate._meaning(f | {"r_usd": 4.7, "r_krw": -2.8}, "x", text)[1]


def test_n1_thursday_miss_is_reported_next_tuesday(world, owner, capsys):
    staged(world)
    live(world)
    world.store.episodes[FX_ID]["rechecked_at"] = TUE.isoformat()
    world.clock.now = (TUE + timedelta(days=7)).replace(hour=12, minute=17)
    assert guard(world) == 1
    assert "lev_gap 당일 재확인 없이" in capsys.readouterr().out


def test_n6_long_field_is_rejected_fast():
    f, c = sample("fx_flip")
    c["channels"]["threads"]["text"] = "a-" * 20000
    start = datetime.now()
    assert any("최대 1000자" in e for e in validate.validate(f, c))
    assert (datetime.now() - start).total_seconds() < 1


@pytest.mark.parametrize("text", ["들어갈 타이밍입니다", "매수는 지금", "사두면 편합니다", "모아가세요", "카톡방 문의", "추+천"])
def test_n_more_solicitation(text):
    assert policy.find_forbidden(text)


@pytest.mark.parametrize("text", ["횡보장에서 손해를 봅니다", "횡보장입니다", "밥 살 때가 됐는데 지갑이 얇습니다",
                                  "정보 장기 보관", "집에 들어갈 때", "회사 두면"])
def test_r4_normal_words_pass(text):
    assert policy.find_forbidden(text) == []


@pytest.mark.parametrize("text", ["수익 보장", "수익 보 장합니다", "원금 보.장해 드립니다", "원금을 보장합니다", "보 장", "보장된 수익", "지금이 살 때입니다"])
def test_r4_guarantee_still_blocked(text):
    assert policy.find_forbidden(text)


@pytest.mark.parametrize("text", ["손실이 갑절", "곱절로 불었다", "반이 날아갔다", "칠쩜칠"])
def test_r4_word_numbers(text):
    assert policy.find_word_numbers(text)


def test_r4_shrunk_base_is_valid_explanation():
    assert not validate._DECAY.search("떨어질수록 줄어든 금액에 3배")
    assert validate._DECAY.search("횡보하면 수익이 줄어듭니다")


def test_r4_half_gone_needs_word_start():
    assert policy.find_word_numbers("기반이 사라졌다") == policy.find_word_numbers("일반이 없어요") == []
