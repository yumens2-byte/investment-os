"""X Engage (예측 투표 + 결과 답글) 단위 테스트 — 네트워크·DB 호출 없음."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import run_x_engage as rx
from engines.x_engage import approval_gate, compose, market, x_client
from engines.x_engage.config import (
    ITEM_POLL,
    ITEM_RESULT,
    POLL_OPTIONS,
    ST_APPROVED,
    ST_AWAITING,
    ST_EXPIRED,
    ST_FAILED,
    ST_HELD,
    ST_POSTED,
    ST_POSTING,
    ST_SHADOW_DONE,
    get_mode,
    is_enabled,
)

UTC = timezone.utc


def kst(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=compose.KST).astimezone(UTC)


# ── 가짜 의존성 ───────────────────────────────────────────────

class FakeStore:
    def __init__(self):
        self.rows: dict[int, dict] = {}
        self.next_id = 1
        self.outcomes: list[str] = []

    def get_item(self, item_type, session):
        for r in self.rows.values():
            if r["item_type"] == item_type and r["session_date"] == session.isoformat():
                return r
        return None

    def recent_outcomes(self, before, limit=30):
        return list(self.outcomes)

    def insert_item(self, row):
        row = dict(row, id=self.next_id)
        self.rows[self.next_id] = row
        self.next_id += 1
        return row

    def update_item(self, item_id, fields):
        self.rows[item_id].update(fields)

    def transition(self, item_id, from_status, fields):
        if self.rows[item_id]["status"] != from_status:
            return False
        self.rows[item_id].update(fields)
        return True

    def awaiting_items(self):
        return [r for r in self.rows.values() if r["status"] in (ST_AWAITING, ST_HELD)]

    def approved_items(self):
        return [r for r in self.rows.values() if r["status"] == ST_APPROVED]

    def expire_overdue(self, now_iso):
        now = datetime.fromisoformat(now_iso)
        n = 0
        for r in self.rows.values():
            if r["status"] in (ST_AWAITING, ST_HELD, ST_APPROVED) and \
                    datetime.fromisoformat(r["approval_expires_at"]) < now:
                r["status"] = ST_EXPIRED
                n += 1
        return n


class FakeGate:
    def __init__(self, decisions=None, fail=False):
        self.sent = []
        self.decisions = decisions or []
        self.acks = []
        self.fail = fail

    def request_approval(self, item, mode, expires_kst):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append((item["id"], mode))
        return "100"

    def poll_decisions(self):
        return list(self.decisions)

    def acknowledge(self, d, note):
        self.acks.append((d["item_id"], note))


class FakeX:
    def __init__(self, fail=False):
        self.polls, self.replies = [], []
        self.fail = fail

    def post_poll(self, text, options, duration):
        if self.fail:
            raise RuntimeError("x down")
        self.polls.append((text, options, duration))
        return "9001"

    def post_reply(self, text, reply_to):
        self.replies.append((text, reply_to))
        return "9002"

    def fetch_poll_votes(self, post_id, options):
        return {"bull": 30, "bear": 10}


class FakeMarket:
    SP500, NASDAQ = market.SP500, market.NASDAQ

    def __init__(self, sp=0.52, nq=0.8):
        self.vals = {market.SP500: sp, market.NASDAQ: nq}

    def session_change_pct(self, symbol, session):
        return self.vals[symbol]


@pytest.fixture(autouse=True)
def _no_viral_log(monkeypatch):
    monkeypatch.setattr(rx, "_record_viral_log", lambda item, post_id: "log-1")


# ── config ───────────────────────────────────────────────────

def test_mode_fail_safe(monkeypatch):
    monkeypatch.setenv("X_ENGAGE_MODE", "LIVE ")
    assert get_mode() == "live"
    monkeypatch.setenv("X_ENGAGE_MODE", "yolo")
    assert get_mode() == "dry_run"
    monkeypatch.delenv("X_ENGAGE_MODE")
    assert get_mode() == "dry_run"
    monkeypatch.delenv("X_ENGAGE_ENABLED", raising=False)
    assert is_enabled() is False


# ── compose ──────────────────────────────────────────────────

@pytest.mark.parametrize("pct,expected", [
    (0.0499, "flat"), (-0.0499, "flat"), (0.05, "bull"), (-0.05, "bear"), (1.2, "bull"),
])
def test_judge(pct, expected):
    assert compose.judge(pct) == expected


def test_streak():
    assert compose.streak("bull", ["bull", "bull", "bear"]) == 3
    assert compose.streak("bear", ["bull"]) == 1
    assert compose.streak("bull", ["flat", "bull"]) == 1
    assert compose.streak("flat", ["flat"]) == 0


def test_session_date_winter_and_summer():
    # 겨울: KST 화 07:37 = ET 월 17:37
    assert compose.session_date_et(kst(2026, 12, 22, 7, 37)) == date(2026, 12, 21)
    # 투표: KST 월 21:07 = ET 월 07:07
    assert compose.session_date_et(kst(2026, 12, 21, 21, 7)) == date(2026, 12, 21)
    # 여름(DST): KST 21:07 = ET 08:07 같은 날
    assert compose.session_date_et(kst(2027, 7, 13, 21, 7)) == date(2027, 7, 13)


def test_poll_deadline_and_duration_follow_dst():
    s = date(2026, 12, 21)
    assert compose.poll_approval_deadline(s) == kst(2026, 12, 21, 23, 20)
    assert compose.poll_duration_minutes(kst(2026, 12, 21, 21, 30), s) == 120
    assert compose.poll_duration_minutes(kst(2026, 12, 21, 23, 27), s) is None
    s2 = date(2027, 7, 13)  # 여름: 개장 22:30 KST
    assert compose.poll_close_at(s2) == kst(2027, 7, 13, 22, 30)


def test_compose_poll_and_result_texts():
    poll = compose.compose_poll(date(2026, 12, 22), "bull", 3)
    assert "12/22(화) 밤 미장" in poll and "황소 3연승 중" in poll and "투자 권유 아님" in poll
    res = compose.compose_result(date(2026, 12, 22), 0.52, -0.1, "bull", 4, {"bull": 30, "bear": 10})
    assert "황소 🐂 승리" in res and "+0.52%" in res and "-0.10%" in res
    assert "황소 4연승 중" in res and "투표 40명 중 적중 75%" in res
    flat = compose.compose_result(date(2026, 12, 22), 0.01, None, "flat", 0, {"bull": 1, "bear": 1})
    assert "보합 — 무승부" in flat and "적중" not in flat and "나스닥" not in flat
    for t in (poll, res, flat):
        assert len(t) <= 280


def test_poll_options_fit_x_limits():
    assert 2 <= len(POLL_OPTIONS) <= 4
    assert all(1 <= len(o) <= 25 for o in POLL_OPTIONS)


# ── market ───────────────────────────────────────────────────

def test_session_change_pct_requires_matching_date():
    rows = [(date(2026, 12, 18), 100.0), (date(2026, 12, 21), 101.0)]
    assert market.session_change_pct("X", date(2026, 12, 21), fetch=lambda s: rows) == 1.0
    assert market.session_change_pct("X", date(2026, 12, 22), fetch=lambda s: rows) is None

    def boom(s):
        raise RuntimeError("net")
    assert market.session_change_pct("X", date(2026, 12, 21), fetch=boom) is None


# ── approval gate ────────────────────────────────────────────

def test_parse_callback():
    assert approval_gate.parse_callback("xe:approve:12") == ("APPROVED", 12)
    assert approval_gate.parse_callback("xe:hold:3") == ("HOLD", 3)
    for bad in ("hs:approve:ep1", "xe:noop:0", "xe:approve:x", "", "xe:approve"):
        assert approval_gate.parse_callback(bad) is None


def test_config_fail_closed(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_PAID_CHANNEL_ID"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(approval_gate.ApprovalError):
        approval_gate._config()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_PAID_CHANNEL_ID", "-100,-200")  # 복수 채널 거부
    with pytest.raises(approval_gate.ApprovalError):
        approval_gate._config()


def test_only_admin_humans_in_approval_channel_count():
    admins = {11}
    ok = {"from": {"id": 11, "is_bot": False}, "message": {"chat": {"id": -100}}}
    assert approval_gate.is_valid_presser(ok, "-100", admins)
    assert not approval_gate.is_valid_presser({**ok, "from": {"id": 12}}, "-100", admins)
    assert not approval_gate.is_valid_presser({**ok, "from": {"id": 11, "is_bot": True}}, "-100", admins)
    assert not approval_gate.is_valid_presser({**ok, "message": {"chat": {"id": -999}}}, "-100", admins)
    assert not approval_gate.is_valid_presser({**ok, "from": {"id": "11"}}, "-100", admins)


def test_redact_hides_token():
    assert "secret123" not in approval_gate._redact("https://api.telegram.org/botsecret123/x", "secret123")


def test_shadow_request_text_is_marked():
    item = {"id": 1, "item_type": "poll", "session_date": "2026-12-22", "body": "본문",
            "poll_options": list(POLL_OPTIONS)}
    t = approval_gate.build_request_text(item, "shadow", "12-22 23:20")
    assert t.startswith("[SHADOW")


def test_parse_poll_votes():
    class R:
        includes = {"polls": [{"options": [
            {"position": 1, "label": POLL_OPTIONS[0], "votes": 7},
            {"position": 2, "label": POLL_OPTIONS[1], "votes": 3}]}]}
    assert x_client.parse_poll_votes(R(), list(POLL_OPTIONS)) == {"bull": 7, "bear": 3}

    class Empty:
        includes = {}
    assert x_client.parse_poll_votes(Empty(), list(POLL_OPTIONS)) is None


# ── gen_poll ─────────────────────────────────────────────────

def test_gen_poll_shadow_enqueues_and_requests_approval():
    store, gate = FakeStore(), FakeGate()
    store.outcomes = ["bull", "bull"]
    out = rx.gen_poll(kst(2026, 12, 21, 21, 7), "shadow", store, gate)
    assert out["result"] == "awaiting_approval"
    row = store.rows[1]
    assert row["item_type"] == ITEM_POLL and row["session_date"] == "2026-12-21"
    assert "황소 2연승 중" in row["body"]
    assert gate.sent == [(1, "shadow")]
    # 같은 세션 두 번째 실행은 건너뜀(멱등)
    assert rx.gen_poll(kst(2026, 12, 21, 21, 30), "shadow", store, gate)["result"] == "skip_exists"


def test_gen_poll_skips_holiday_weekend_and_late():
    store, gate = FakeStore(), FakeGate()
    assert rx.gen_poll(kst(2026, 12, 25, 21, 7), "shadow", store, gate)["result"] == "skip_non_market_day"
    assert rx.gen_poll(kst(2026, 12, 26, 21, 7), "shadow", store, gate)["result"] == "skip_non_market_day"
    assert rx.gen_poll(kst(2026, 12, 21, 23, 25), "shadow", store, gate)["result"] == "skip_too_late"
    assert store.rows == {}


def test_gen_poll_dry_run_touches_nothing():
    class NoStore:
        def __getattr__(self, name):
            raise AssertionError(f"dry_run 에서 store.{name} 호출")
    gate = FakeGate()
    out = rx.gen_poll(kst(2026, 12, 21, 21, 7), "dry_run", NoStore(), gate)
    assert out["result"] == "dry_run" and gate.sent == []


def test_gen_poll_marks_failed_when_telegram_fails():
    store = FakeStore()
    out = rx.gen_poll(kst(2026, 12, 21, 21, 7), "shadow", store, FakeGate(fail=True))
    assert out["result"] == "approval_request_failed"
    assert store.rows[1]["status"] == ST_FAILED


# ── gen_result ───────────────────────────────────────────────

def _posted_poll(store, session="2026-12-21", status=ST_POSTED, post_id="9001"):
    return store.insert_item({
        "item_type": ITEM_POLL, "session_date": session, "status": status,
        "body": "poll", "poll_options": list(POLL_OPTIONS), "x_post_id": post_id,
        "approval_expires_at": kst(2026, 12, 21, 23, 20).isoformat(),
    })


def test_gen_result_needs_poll_and_market_data():
    store, gate = FakeStore(), FakeGate()
    now = kst(2026, 12, 22, 7, 37)
    assert rx.gen_result(now, "live", store, gate, FakeMarket(), FakeX())["result"] == "skip_no_poll"
    _posted_poll(store)
    assert rx.gen_result(now, "live", store, gate, FakeMarket(sp=None), FakeX())["result"] == "skip_no_market_data"


def test_gen_result_live_builds_reply_with_votes_and_streak():
    store, gate = FakeStore(), FakeGate()
    _posted_poll(store)
    store.outcomes = ["bull"]
    out = rx.gen_result(kst(2026, 12, 22, 7, 37), "live", store, gate, FakeMarket(), FakeX())
    assert out["result"] == "awaiting_approval"
    row = store.rows[2]
    assert row["item_type"] == ITEM_RESULT and row["outcome"] == "bull"
    assert row["reply_to_post_id"] == "9001"
    assert "황소 2연승 중" in row["body"] and "적중 75%" in row["body"]
    assert row["approval_expires_at"] == kst(2026, 12, 22, 12, 0).isoformat()


# ── publish ──────────────────────────────────────────────────

def _awaiting_poll(store, expires=None):
    return store.insert_item({
        "item_type": ITEM_POLL, "session_date": "2026-12-21", "status": ST_AWAITING,
        "body": "poll body", "poll_options": list(POLL_OPTIONS),
        "approval_expires_at": (expires or kst(2026, 12, 21, 23, 20)).isoformat(),
    })


def test_publish_live_posts_once_after_approval():
    store, x = FakeStore(), FakeX()
    item = _awaiting_poll(store)
    gate = FakeGate([{"item_id": item["id"], "decision": "APPROVED", "callback_id": "c"}])
    now = kst(2026, 12, 21, 21, 30)
    out = rx.publish(now, "live", store, gate, x)
    assert out["posted"][0]["result"] == ST_POSTED
    assert store.rows[item["id"]]["x_post_id"] == "9001"
    assert x.polls[0][2] == 120  # 개장(23:30 KST)까지
    # 같은 콜백이 다시 보여도(ack 안 함) 두 번 게시하지 않는다
    rx.publish(now + timedelta(minutes=10), "live", store, gate, x)
    assert len(x.polls) == 1


def test_publish_shadow_never_posts():
    store, x = FakeStore(), FakeX()
    item = _awaiting_poll(store)
    gate = FakeGate([{"item_id": item["id"], "decision": "APPROVED"}])
    rx.publish(kst(2026, 12, 21, 21, 30), "shadow", store, gate, x)
    assert store.rows[item["id"]]["status"] == ST_SHADOW_DONE and x.polls == []


def test_publish_without_approval_or_with_hold_does_not_post():
    store, x = FakeStore(), FakeX()
    a = _awaiting_poll(store)
    rx.publish(kst(2026, 12, 21, 21, 30), "live", store, FakeGate([]), x)
    assert store.rows[a["id"]]["status"] == ST_AWAITING
    gate = FakeGate([{"item_id": a["id"], "decision": "APPROVED"},
                     {"item_id": a["id"], "decision": "HOLD"}])  # 마지막 결정이 보류
    rx.publish(kst(2026, 12, 21, 21, 40), "live", store, gate, x)
    assert store.rows[a["id"]]["status"] == ST_HELD and x.polls == []


def test_publish_ignores_approval_after_expiry():
    store, x = FakeStore(), FakeX()
    a = _awaiting_poll(store)
    gate = FakeGate([{"item_id": a["id"], "decision": "APPROVED"}])
    rx.publish(kst(2026, 12, 21, 23, 25), "live", store, gate, x)
    assert store.rows[a["id"]]["status"] == ST_EXPIRED and x.polls == []


def test_publish_failure_is_not_retried():
    store, x = FakeStore(), FakeX(fail=True)
    a = _awaiting_poll(store)
    gate = FakeGate([{"item_id": a["id"], "decision": "APPROVED"}])
    rx.publish(kst(2026, 12, 21, 21, 30), "live", store, gate, x)
    assert store.rows[a["id"]]["status"] == ST_FAILED
    x.fail = False
    rx.publish(kst(2026, 12, 21, 21, 40), "live", store, gate, x)
    assert x.polls == []


def test_publish_concurrent_claim_blocks_second_post():
    store, x = FakeStore(), FakeX()
    a = _awaiting_poll(store)
    store.rows[a["id"]]["status"] = ST_APPROVED
    orig = store.transition

    def racing(item_id, from_status, fields):
        if fields.get("status") == ST_POSTING:
            store.rows[item_id]["status"] = ST_POSTING  # 다른 실행이 먼저 선점
            return False
        return orig(item_id, from_status, fields)
    store.transition = racing
    rx.post_approved(kst(2026, 12, 21, 21, 30), "live", store, x)
    assert x.polls == []


def test_result_reply_without_target_fails_closed():
    store, x = FakeStore(), FakeX()
    r = store.insert_item({
        "item_type": ITEM_RESULT, "session_date": "2026-12-21", "status": ST_APPROVED,
        "body": "result", "reply_to_post_id": None,
        "approval_expires_at": kst(2026, 12, 22, 12, 0).isoformat(),
    })
    rx.post_approved(kst(2026, 12, 22, 8, 0), "live", store, x)
    assert store.rows[r["id"]]["status"] == ST_FAILED and x.replies == []


def test_main_exits_when_disabled(monkeypatch):
    monkeypatch.delenv("X_ENGAGE_ENABLED", raising=False)
    assert rx.main(["--step", "publish"]) == 0


# ── 스키마 미적용 가드 (PGRST205 — 2026-12-22 run 51053400024) ─────

class _PgrstError(Exception):
    def __init__(self, code, message):
        super().__init__(str({"code": code, "message": message, "hint": "Perhaps you meant the table 'public.ia_engagement_events'"}))
        self.code = code
        self.message = message


def test_missing_table_error_detects_pgrst205_code():
    from engines.x_engage import queue_store as qs
    assert qs.is_missing_table_error(_PgrstError("PGRST205", "Could not find the table 'public.x_engage_queue' in the schema cache"))
    # 코드 속성이 없어도 메시지로 구분한다
    assert qs.is_missing_table_error(RuntimeError("Could not find the table 'public.x_engage_queue' in the schema cache"))
    assert not qs.is_missing_table_error(RuntimeError("connection reset by peer"))


def test_ensure_table_raises_schema_not_ready_with_migration_hint(monkeypatch):
    from engines.x_engage import queue_store as qs

    class _Query:
        def select(self, *_):
            return self

        def limit(self, *_):
            return self

        def execute(self):
            raise _PgrstError("PGRST205", "Could not find the table 'public.x_engage_queue' in the schema cache")

    class _Client:
        def table(self, name):
            assert name == "x_engage_queue"
            return _Query()

    monkeypatch.setattr(qs, "_client", lambda: _Client())
    with pytest.raises(qs.SchemaNotReady) as ei:
        qs.ensure_table()
    assert "db/x_engage_schema.sql" in str(ei.value) and "reload schema" in str(ei.value)


def test_ensure_table_passes_when_table_exists(monkeypatch):
    from engines.x_engage import queue_store as qs

    class _Query:
        def select(self, *_):
            return self

        def limit(self, *_):
            return self

        def execute(self):
            return type("R", (), {"data": []})()

    class _Client:
        def table(self, _name):
            return _Query()

    monkeypatch.setattr(qs, "_client", lambda: _Client())
    assert qs.ensure_table() is None


def test_ensure_table_reraises_other_errors(monkeypatch):
    from engines.x_engage import queue_store as qs

    class _Query:
        def select(self, *_):
            return self

        def limit(self, *_):
            return self

        def execute(self):
            raise RuntimeError("connection reset by peer")

    class _Client:
        def table(self, _name):
            return _Query()

    monkeypatch.setattr(qs, "_client", lambda: _Client())
    with pytest.raises(RuntimeError, match="connection reset"):
        qs.ensure_table()


def test_main_exits_78_when_schema_not_ready(monkeypatch):
    from engines.x_engage import queue_store as qs
    monkeypatch.setattr(rx, "is_enabled", lambda: True)
    monkeypatch.setattr(rx, "get_mode", lambda: "shadow")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def _boom():
        raise qs.SchemaNotReady(qs.MIGRATION_HINT)

    monkeypatch.setattr(qs, "ensure_table", _boom)
    assert rx.EXIT_SCHEMA_NOT_READY == 78
    assert rx.main(["--step", "publish"]) == 78


def test_main_actions_schema_not_ready_warns_and_exits_zero(monkeypatch, tmp_path, capsys):
    """GitHub Actions 에서는 10분 크론 실패·경보 반복 없이 경고 주석·요약만 남기고 성공 종료한다."""
    from engines.x_engage import queue_store as qs
    monkeypatch.setattr(rx, "is_enabled", lambda: True)
    monkeypatch.setattr(rx, "get_mode", lambda: "live")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    def _boom():
        raise qs.SchemaNotReady(qs.MIGRATION_HINT)

    monkeypatch.setattr(qs, "ensure_table", _boom)
    assert rx.main(["--step", "publish"]) == 0
    out = capsys.readouterr().out
    assert "::warning title=X Engage 설정 미완료::" in out
    assert "db/x_engage_schema.sql" in out
    text = summary.read_text(encoding="utf-8")
    assert "X Engage 설정 미완료" in text and "db/x_engage_schema.sql" in text


def test_main_actions_other_schema_error_still_raises(monkeypatch):
    """PGRST205 가 아닌 오류(장애)는 조용히 삼키지 않는다."""
    from engines.x_engage import queue_store as qs
    monkeypatch.setattr(rx, "is_enabled", lambda: True)
    monkeypatch.setattr(rx, "get_mode", lambda: "shadow")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    def _fail():
        raise RuntimeError("connection reset by peer")

    monkeypatch.setattr(qs, "ensure_table", _fail)
    with pytest.raises(RuntimeError, match="connection reset"):
        rx.main(["--step", "publish"])


def test_main_dry_run_does_not_touch_schema(monkeypatch):
    from engines.x_engage import queue_store as qs
    monkeypatch.setattr(rx, "is_enabled", lambda: True)
    monkeypatch.setattr(rx, "get_mode", lambda: "dry_run")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def _must_not_be_called():
        raise AssertionError("dry_run 에서는 DB를 건드리면 안 된다")

    monkeypatch.setattr(qs, "ensure_table", _must_not_be_called)
    assert rx.main(["--step", "publish"]) == 0
