"""T-16 더미 전체 실행과 글자 배치 검사."""
import json
from itertools import combinations

import pytest

from feebiz import config, pipeline, render, topics, tts, video
from feebiz.tests.conftest import WEEK, sample


def assert_layout(c, safe):
    for name, (x0, y0, x1, y1), box in c.texts:
        assert box[0] - 1 <= x0 and x1 <= box[2] + 1 and box[1] - 1 <= y0 and y1 <= box[3] + 1, f"{name} 상자 이탈"
        assert safe[0] <= x0 and x1 <= safe[2] and safe[1] <= y0 and y1 <= safe[3], f"{name} 안전 영역 이탈"
    for (a, p, _), (b, q, _) in combinations(c.texts, 2):
        assert p[2] <= q[0] or q[2] <= p[0] or p[3] <= q[1] or q[3] <= p[1], f"{a}·{b} 겹침"


@pytest.mark.parametrize("longest", [False, True])
@pytest.mark.parametrize("topic", config.TOPICS)
def test_text_never_clipped_or_overlapping(topic, longest):
    """모든 장면·말풍선 단계·자막 조합에서 글자가 잘리거나 겹치지 않는다."""
    f, c = sample(topic)
    if longest:
        f = topics.longest_facts(topic) | {"episode_id": f["episode_id"], "sample": True}
    for sid, step, sub, _ in sorted({(k[0], k[1], k[2], 0) for k in video.frame_keys(c, tts.subtitles(c, f, 23.0))}):
        assert_layout(render.scene(f, c, sid, sub, step), config.SAFE_BOX)
    assert_layout(render.cover(f, c), config.SAFE_BOX)
    assert_layout(render.card(f, c), (60, 60, 1020, 1310))


@pytest.mark.parametrize("topic", config.TOPICS)
def test_maximum_length_copy_fits(topic):
    """검사기가 허용하는 최대 길이의 글도 그려진다."""
    f, c = sample(topic)

    def fill(n):
        return ("가나다라마 " * 20)[:n].strip().ljust(n, "가")
    for s in c["scenes"]:
        if "screen" in s:
            s["screen"] = fill(config.SCREEN_MAX[s["id"]])
        if "lines" in s:
            s["lines"] = [{"speaker": "가" * config.TALK_SPEAKER_MAX, "text": fill(config.TALK_TEXT_MAX)},
                          {"speaker": "나", "text": fill(config.TALK_TEXT_MAX)}]
    c["channels"]["instagram"]["cover"] = fill(config.IG_COVER_MAX)
    c["channels"]["threads"]["card"] = fill(config.THREADS_CARD_MAX)
    for sid in config.SCENE_IDS:
        assert_layout(render.scene(f, c, sid, fill(tts.SUBTITLE_MAX)), config.SAFE_BOX)
    assert_layout(render.cover(f, c), config.SAFE_BOX)
    assert_layout(render.card(f, c), (60, 60, 1020, 1310))


def test_overflow_raises():
    c = render.Canvas((1080, 1920), render.BG_TOP, render.BG_BOTTOM)
    with pytest.raises(render.RenderError):
        c.text("x", "가" * 400, (70, 300, 950, 400), 60, 40)


def test_subtitles_follow_voice():
    f, c = sample("fx_flip")
    subs = tts.subtitles(c, f, 20.0)
    assert subs[0][0] == 0 and subs[-1][1] == pytest.approx(20.0, abs=0.01)
    assert all(a[1] == b[0] for a, b in zip(subs, subs[1:], strict=False))
    assert " ".join(s[2] for s in subs).startswith("손실이 더 있었습니다 SOXL, 달러로 -7.7%")


def test_voice_too_long_is_rejected(tmp_path):
    with pytest.raises(tts.TTSError, match="초과"):
        tts._fit(tmp_path / "a", tmp_path / "b", 30.0)


def test_t16_full_dummy_run(world, monkeypatch, tmp_path):
    """T-16 dry_run 전체 실행 → 24초 영상 3개, 문구 12종, DB·외부 호출 0건."""
    monkeypatch.undo()                                      # world 의 영상 합성 대체를 되돌린다
    c = pipeline.Context(mode="dry_run", now=lambda: world.clock.now, out_root=tmp_path, store=world.store)
    assert pipeline.run_weekly(c, WEEK) == 0
    videos = sorted(tmp_path.glob("*/video.mp4"))
    assert len(videos) == 3
    for v in videos:
        p = video.probe(v)
        assert p["duration"] == pytest.approx(24.0, abs=0.1)
        assert (p["width"], p["height"], p["video"], p["pix_fmt"], p["audio"], p["fps"]) == (
            1080, 1920, "h264", "yuv420p", "aac", "30/1")
        assert (v.parent / "cover.jpg").stat().st_size > 10_000 and (v.parent / "card.jpg").stat().st_size > 10_000
    texts = json.loads((tmp_path / "copies.json").read_text(encoding="utf-8"))
    assert len(texts) == 12 and len({t["body"] for t in texts}) == 12
    assert all(config.DISCLAIMER in t["body"] and "{" not in t["body"] for t in texts)
    assert world.store.writes == 0 and world.z.calls == []
