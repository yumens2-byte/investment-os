"""feebiz 테스트 공통 — 네트워크·비밀값 없이 가짜 클라이언트로 실행한다 (DN2027_0156)."""
from __future__ import annotations

import copy as copylib
import json
import socket
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from feebiz import config, facts, ledger, pipeline, topics, validate
from feebiz.zernio_v2 import ZernioV2
from gen.nuna_weekly.backends import TTSResult
from gen.nuna_weekly.backends.tts import DummyTTS

WEEK = date(2027, 1, 11)
SUNDAY = datetime(2027, 1, 10, 21, 30, tzinfo=config.KST)
ENV = {"ZERNIO_API_KEY": "fake-main-key-1", "ZERNIO_API_SUB_KEY": "fake-sub-key-22",
       **{v: f"acct-{k}-0001" for k, v in config.ACCOUNT_ENV.items()}}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    def blocked(*a, **k):
        raise AssertionError("테스트에서 네트워크 연결 시도")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GEMINI_API_SUB_PAY_KEY", "NOTION_API_KEY", "RUN_MODE",
              "GITHUB_EVENT_NAME", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(k, raising=False)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")          # shadow·live 는 Actions 에서만 허용된다


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    for k in ("GITHUB_REPOSITORY_OWNER", "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
        monkeypatch.setenv(k, "the-owner")


def sample(topic, week=WEEK, **over):
    """(facts, copy) — 통과하는 원고 한 벌."""
    eid = topics.episode_id(week, topic)
    f = facts.sample_facts(topic) | {"episode_id": eid, "sample": False}
    if topic in config.NUMBER_TOPICS:
        f["asof"] = (week - timedelta(days=3)).isoformat()
    raw = json.loads((config.FIXTURES / "sample_copies.json").read_text(encoding="utf-8"))[topic]
    return f | over, copylib.deepcopy(raw) | {"episode_id": eid}


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeZernio:
    """HTTP 수준의 가짜 Zernio v2. on(platform, 결과|예외)로 예약 응답을 바꾼다."""

    def __init__(self):
        self.calls, self.posts, self.rules, self.deleted = [], [], {}, []
        self.metrics, self.legs = {}, {}

    def count(self, method, path):
        return sum(1 for m, p in self.calls if m == method and p == path)

    def request(self, method, url, params=None, headers=None, data=None, timeout=None, allow_redirects=True):
        if url.startswith("https://store.test/"):
            assert "Authorization" not in headers
            return Response(200, {})
        path = url.removeprefix(config.ZERNIO_BASE)
        self.calls.append((method, path))
        body = json.loads(data) if data else None
        if path == "/media/uploads":
            n = len(self.calls)
            return Response(201, {"id": f"up{n}", "uploadUrl": f"https://store.test/{n}?sig=secret",
                                  "url": f"https://media.test/{n}-{body['filename']}", "expiresIn": 3600})
        if path.endswith("/complete"):
            return Response(200, {"id": "u", "url": "https://media.test/done.bin", "status": "completed"})
        if path == "/posts/validations":
            return Response(200, {"valid": True, "issues": [], "destinations": []})
        if path == "/posts":
            platform = body["platforms"][0]["platform"]
            self.posts.append((body, headers["Idempotency-Key"]))
            rule = self.rules.get(platform)
            if isinstance(rule, Exception):
                raise rule
            if rule:
                return Response(*rule)
            return Response(201, {"id": f"post-{platform}-{len(self.posts)}", "status": "scheduled",
                                  "platforms": [{"platform": platform, "status": "pending"}]})
        if method == "DELETE":
            self.deleted.append(path.split("/")[-1])
            return Response(200, {"id": self.deleted[-1], "deleted": True})
        if path == "/metrics/posts":
            rule = self.metrics
            if isinstance(rule, tuple):
                return Response(*rule)
            ids = params["postId"].split(",")
            return Response(200, {"data": [r for i in ids for r in rule.get(i, [])],
                                  "pagination": {"nextCursor": None, "hasMore": False}, "meta": {"missingIds": []}})
        if path.startswith("/posts/"):
            return Response(200, {"id": path.split("/")[-1], "platforms": self.legs[path.split("/")[-1]]})
        if path == "/account-health":
            return Response(200, {})
        raise AssertionError(f"예상하지 못한 호출 {method} {path}")


class FakeQuotes:
    """sample() 의 수치를 그대로 재현하는 시세. data 를 바꿔 재확인 결과를 바꾼다."""

    def __init__(self, asof=WEEK - timedelta(days=3)):
        base, self.asof = date(2025, 12, 31), asof
        self.data = {"SOXL": {base: 100.0, asof: 92.3}, "SOXX": {base: 100.0, asof: 104.6},
                     config.FX_SYMBOL: {base: 1439.0, asof: 1335.4}}

    def roll(self, day):
        """같은 값으로 새 거래일 종가를 추가한다."""
        for v in self.data.values():
            v[day] = v[self.asof]

    def bars(self, symbol):
        v = self.data[symbol]
        if isinstance(v, Exception):
            raise v
        return v


class CountingTTS(DummyTTS):
    """유료 백엔드 자리에 넣는 계수기."""
    name = "counting"

    def __init__(self):
        self.calls = 0

    def synthesize(self, text, voice, style, out_wav):
        self.calls += 1
        r = super().synthesize(text, voice, style, out_wav)
        return TTSResult(r.path, r.seconds, input_tokens=80, output_tokens=round(r.seconds * 25))


@pytest.fixture
def world(monkeypatch, tmp_path):
    """shadow/live 통합 환경. 영상 합성만 빈 파일로 대신한다."""
    z, clock = FakeZernio(), SimpleNamespace(now=SUNDAY)
    monkeypatch.setattr(pipeline.video, "compose",
                        lambda f, c, subs, voice, out: out.write_bytes(b"mp4" + f["topic"].encode()) and out)
    monkeypatch.setattr(pipeline.video, "probe", lambda p: {"duration": 24.0})
    store, tts, quotes = ledger.MemoryStore(), CountingTTS(), FakeQuotes()
    pages = []

    def notion(rows, week):
        pages.append(rows)
        return "page-1"

    def ctx(mode="shadow", **kw):
        return pipeline.Context(mode=mode, now=lambda: clock.now, out_root=tmp_path, store=store, yahoo=quotes, tts_backend=tts,
                                zernio_factory=lambda a: ZernioV2(a, session=z), notion=notion, **kw)

    def seed(status="FACTS_OK", copies=True):
        for t in config.TOPICS:
            f, c = sample(t)
            pub = topics.publish_date(WEEK, t)
            store.episodes[f["episode_id"]] = {
                "episode_id": f["episode_id"], "week_start": WEEK.isoformat(), "publish_date": pub.isoformat(),
                "topic": t, "mode": "shadow", "status": status, "facts_json": f, "media_json": None,
                "scheduled_for": topics.scheduled_for(pub).isoformat(), "last_error": None, "rechecked_at": None}
            if copies:
                store.copies[f["episode_id"]] = {"copy_json": c, "copy_sha256": validate.copy_sha256(c),
                                                 "task_version": config.TASK_VERSION, "repo_sha": "a" * 40}

    return SimpleNamespace(z=z, clock=clock, store=store, tts=tts, quotes=quotes, pages=pages, ctx=ctx, seed=seed,
                           status=lambda: [store.episodes[topics.episode_id(WEEK, t)]["status"] for t in config.TOPICS])
