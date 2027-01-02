"""T-01~T-03 계산·수집·조건, 기간 규칙."""
from datetime import date, datetime, timedelta

import pytest

from feebiz import config, facts, pipeline, topics
from feebiz.tests.conftest import WEEK, Response

NOW = datetime(2027, 1, 10, 6, 17, tzinfo=config.KST)     # 일요일 → 기준일 2027-01-08(금)


def bars(end, n=520, value=100.0, last=None):
    out, d = {}, end
    while len(out) < n:
        if d.weekday() < 5:
            out[d] = value
        d -= timedelta(days=1)
    if last is not None:
        out[end] = last
    return out


class Yahoo:
    def __init__(self, **over):
        fri = date(2027, 1, 8)
        self.data = {s: bars(fri) for s in (*config.CANDIDATES, "SOXX", config.FX_SYMBOL)}
        self.data[config.FX_SYMBOL] = bars(fri, value=1400.0)
        self.data.update(over)

    def bars(self, s):
        v = self.data[s]
        if isinstance(v, Exception):
            raise v
        return v


def test_t01_krw_return_matches_reported_cases():
    """T-01 SOXL -7.7% → -14.3%, SCHD +31.1% → +21.7%."""
    assert round(topics.krw_return(-7.7, 1439.0, 1335.4), 1) == -14.3
    assert round(topics.krw_return(31.1, 1439.0, 1335.4), 1) == 21.7


@pytest.mark.parametrize("over", [
    {"KRW=X": facts.FactsError("없음")},
    {"KRW=X": {date(2027, 1, 8): 1400.0}},                 # 시작일 환율 없음
    {"KRW=X": bars(date(2026, 12, 31), value=1400.0)},     # 오래됨
])
def test_t02_missing_or_stale_data_stops(world, over):
    """T-02 환율이 비었거나 오래되면 중단하고 유료 호출 0건."""
    c = world.ctx()
    c.now, c.yahoo = (lambda: NOW), Yahoo(**over)
    assert pipeline.run_facts(c, WEEK) == 1
    assert world.status()[0] == "PLANNED" and world.status()[2] == "FACTS_OK"
    world.store.copies.clear()
    assert pipeline.run_weekly(c, WEEK) == 1
    assert world.tts.calls == 0 and world.store.costs == []


def test_t02_stale_facts_block_paid_step(world):
    """T-02 저장된 사실이 오래됐으면 음성을 부르지 않는다."""
    world.seed()
    world.clock.now = datetime(2027, 1, 20, 12, 0, tzinfo=config.KST)
    assert pipeline.run_weekly(world.ctx(), WEEK) == 1
    assert world.tts.calls == 1                             # 수치가 없는 ant_talk 만
    assert world.status()[:2] == ["FACTS_OK", "FACTS_OK"]


def test_t03_boundaries():
    """T-03 2.9%p 는 건너뛰고 3.0%p 는 진행. 레버리지는 4.9 / 5.0."""
    assert not topics.fx_flip_ok(10.0, 12.9)
    assert topics.fx_flip_ok(10.0, 13.0)
    assert topics.fx_flip_ok(1.0, -0.5)
    assert not topics.fx_flip_ok(0.04, -0.04)               # 화면에 0.0% 로 보이는 반전은 쓰지 않는다
    assert not topics.lev_gap_ok(10.1, 5.0)
    assert topics.lev_gap_ok(10.0, 5.0)
    assert not topics.lev_gap_ok(-90.0, -40.0)              # 단순 3배가 -100% 이하


@pytest.mark.parametrize(("end_price", "want"), [(102.9, "SKIPPED"), (103.1, "FACTS_OK")])
def test_t03_pipeline_status(world, end_price, want):
    """T-03 조건 미달은 SKIPPED."""
    fri = date(2027, 1, 8)
    fx = bars(fri, value=1000.0, last=1000.0 * (end_price / 100))   # 주가 0% 이면 차이 = 환율 변화
    c = world.ctx()
    c.now, c.yahoo = (lambda: NOW), Yahoo(**{"KRW=X": fx})
    assert pipeline.run_facts(c, WEEK) == 0
    assert world.status()[0] == want


def test_facts_rerun_keeps_result_and_records(world):
    c = world.ctx()
    c.now, c.yahoo = (lambda: NOW), Yahoo(SOXL=bars(date(2027, 1, 8), last=60.0), TSLA=bars(date(2027, 1, 8), last=150.0))
    c.yahoo.data["KRW=X"] = bars(date(2027, 1, 8), value=1400.0, last=1300.0)
    assert pipeline.run_facts(c, WEEK) == 0
    f = world.store.episodes["feebiz-20270112-fx_flip"]["facts_json"]
    assert (f["symbol"], f["asof"], f["values"]["R_USD"]) == ("TSLA", "2027-01-08", "+50.0%")
    c.yahoo = Yahoo()
    assert pipeline.run_facts(c, WEEK) == 0
    assert world.store.episodes["feebiz-20270112-fx_flip"]["facts_json"] == f


def test_dry_run_writes_nothing(world):
    c = world.ctx("dry_run")
    c.now, c.yahoo = (lambda: NOW), Yahoo()
    assert pipeline.run_facts(c, WEEK) == 0
    assert world.store.writes == 0


def test_recent_symbols_are_avoided():
    c = [{"symbol": s, "r_usd": 0.0, "r_krw": d} for s, d in (("SOXL", 9.0), ("TSLA", 7.0), ("AAPL", 1.0))]
    assert topics.select_fx_flip(c, [])["symbol"] == "SOXL"
    assert topics.select_fx_flip(c, ["SOXL"])["symbol"] == "TSLA"
    assert topics.select_fx_flip(c, ["SOXL", "TSLA"])["symbol"] == "TSLA"
    assert topics.select_fx_flip(c[2:], []) is None


def test_period_rule():
    """연초 거래일이 5일 미만이면 최근 1년, 이상이면 연초 대비."""
    kind, label, base = facts.pick_period(bars(date(2027, 1, 7)), date(2027, 1, 7))
    assert (kind, label, base) == ("ytd", "2027년 연초 대비", date(2026, 12, 31))
    kind, label, base = facts.pick_period(bars(date(2027, 1, 6)), date(2027, 1, 6))
    assert (kind, label, base) == ("1y", "최근 1년", date(2026, 1, 6))
    assert facts.pick_period(bars(date(2026, 12, 31)), date(2026, 12, 31))[1] == "2026년 연초 대비"
    with pytest.raises(facts.FactsError):
        facts.pick_period(bars(date(2026, 12, 31), n=50), date(2026, 12, 31))


def test_unfinished_session_is_ignored():
    d = bars(date(2027, 1, 11))
    assert max(facts.completed(d, datetime(2027, 1, 11, 15, 0, tzinfo=config.NY))) == date(2027, 1, 8)
    assert max(facts.completed(d, datetime(2027, 1, 11, 17, 0, tzinfo=config.NY))) == date(2027, 1, 11)


def test_yahoo_client_retries_and_parses():
    good = {"chart": {"result": [{"meta": {"exchangeTimezoneName": "America/New_York"},
                                  "timestamp": [1799418600, 1799505000],
                                  "indicators": {"quote": [{"close": [1.5, None]}]}}]}}
    replies = [Response(500, {}), Response(200, good)]

    class S:
        def get(self, *a, **k):
            return replies.pop(0)

    c = facts.YahooClient(S(), sleep=lambda s: None)
    assert list(c.bars("SOXL").values()) == [1.5]
    with pytest.raises(facts.FactsError):
        facts.parse_chart("SOXL", {"chart": {"result": None}})


def test_week_rules():
    sun = datetime(2027, 1, 10, 6, 17, tzinfo=config.KST)
    assert topics.target_week_start(sun) == WEEK
    assert topics.target_week_start(sun + timedelta(days=2)) == WEEK
    assert topics.episode_id(WEEK, "fx_flip") == "feebiz-20270112-fx_flip"
    for bad in ("2027-01-12", "20270111", "", "2027-1-11"):
        with pytest.raises(topics.TopicError):
            topics.parse_week_start(bad)
    tags = [topics.topic_tag(topics.publish_date(WEEK, t), t) for t in config.TOPICS]
    assert tags[0] != tags[1] and tags[1] != tags[2]
