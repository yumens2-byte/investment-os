"""T-05~T-08 원고 검사."""
import json
import re
import subprocess
import sys

import pytest

from feebiz import channels, config, policy, topics, validate
from feebiz.tests.conftest import WEEK, sample


def errors(topic, edit):
    f, c = sample(topic)
    edit(c)
    return validate.validate(f, c)


@pytest.mark.parametrize("topic", config.TOPICS)
def test_samples_pass(topic):
    f, c = sample(topic)
    assert validate.validate(f, c) == []


@pytest.mark.parametrize("text", ["-7.7% 손실이었다", "손실 14 퍼센트", "십사 퍼센트 손실", "칠점칠 프로 손실", "환율 1,439원",
                                  "－７.７％ 손실", "2026년 손실"])
def test_t05_raw_numbers_blocked(text):
    """T-05 자리표시 대신 숫자를 직접 쓰면 차단."""
    e = errors("fx_flip", lambda c: c["scenes"][0].update(screen=text))
    assert any("숫자를 직접 씀" in x for x in e)


@pytest.mark.parametrize("text", [
    "추천", "추천합니다", "추 천 종목", "추.천", "목표가", "목표 가", "한강 물 온도", "한강 갔다", "한 강 물", "자살", "투신했다",
    "극단적 선택", "뛰어내릴 뻔", "지금 사세요", "사야 합니다", "지금이 기회", "매수 타이밍", "매수하세요", "수익 보장", "보장해요",
    "담으세요", "오를 겁니다", "떨어질 것", "긴급", "속보", "무조건 간다", "개돼지", "머스크가", "버 핏", "팔지 마", "사라고 했다",
    "추\u200b천", "100% 오른다"])
def test_t06_forbidden(text):
    """T-06 금칙어와 활용형·우회 표기 차단."""
    assert policy.find_forbidden(text), text


@pytest.mark.parametrize("text", [
    "원금이 사라졌다", "당한 강세장", "투자해 보니", "투자 정보 장기 보관", "보호구역", "순매수 상위", "손실이 더 있었습니다",
    "환전 전에 저장해 두세요", "같이 물린 친구에게 공유해 주세요", "지금 사무실이야", "부담자체", "팔로우", "매수한 날부터"])
def test_t06_no_false_positive(text):
    assert policy.find_forbidden(text) == [], text


def test_t06_applied_to_every_field():
    for topic in config.TOPICS:
        f, c = sample(topic)
        for where, _ in validate.walk(c):
            bad = json.loads(json.dumps(c))
            node, parts = bad, re.findall(r"[a-z_]+|\[\d\]", where)
            if parts[0] == "scenes":
                node = next(s for s in bad["scenes"] if s["id"] == parts[1])
                if parts[2] == "lines":
                    node = node["lines"][int(parts[3][1])]
            else:
                node = bad["channels"][parts[1]]
            node[parts[-1]] = "목표가 공개"
            assert any("금칙어" in x for x in validate.validate(f, bad)), where


@pytest.mark.parametrize("topic", config.TOPICS)
def test_t07_longest_values_fit_channel_limits(topic):
    """T-07 자리표시에 가장 긴 값을 넣어도 4채널 기준을 지킨다."""
    _, c = sample(topic)
    f = topics.longest_facts(topic) | {"episode_id": c["episode_id"]}
    assert validate.validate(f, c) == []
    v = validate.longest_values(f)
    ch = {p: {k: validate.substitute(t, v) for k, t in d.items()} for p, d in c["channels"].items()}
    assert len(ch["youtube"]["title"]) <= 40
    assert len(ch["instagram"]["caption"].split("\n")[0]) <= 30 and len(ch["instagram"]["caption"]) <= 300
    assert len(ch["facebook"]["caption"]) <= 200
    assert 120 <= len(ch["threads"]["text"]) <= 250
    t = channels.texts(f, c, topics.publish_date(WEEK, topic))
    assert len(t["threads"]["body"]) <= 500 and len(t["threads"]["first_comment"]) <= 500


def test_t08_sql_is_single_insert():
    """T-08 저장 문장은 feebiz_copies INSERT 1개뿐이며 본문으로 빠져나갈 수 없다."""
    f, c = sample("ant_talk")
    c["channels"]["youtube"]["description"] += " '); DROP TABLE x; -- $fbz0$"
    c["channels"]["youtube"]["description"] = c["channels"]["youtube"]["description"].replace("$fbz0$", "$fbz0$ 끝")
    # 숫자 0 은 원고 규칙에 걸리므로 인용 함수만 따로 확인한다
    assert validate._dollar(c["channels"]["youtube"]["description"]).startswith("$fbz1$")
    f, c = sample("fx_flip")
    c["channels"]["facebook"]["caption"] = c["channels"]["facebook"]["caption"].replace("성적표입니다.", "성적표'); DELETE;--")
    sql = validate.emit_sql(f, c, "a" * 40)
    m = re.fullmatch(r"INSERT INTO public\.feebiz_copies \(episode_id, copy_json, copy_sha256, task_version, repo_sha\) "
                     r"VALUES \('feebiz-20270112-fx_flip', (\$fbz\d+\$)(.*)\1::jsonb, '([0-9a-f]{64})', '1\.0\.0', 'a{40}'\);",
                     sql, re.S)
    assert m and m[1] not in m[2]
    assert json.loads(m[2]) == c and validate.copy_sha256(json.loads(m[2])) == m[3]


def test_t08_refuses_bad_copy_and_sha():
    f, c = sample("fx_flip")
    with pytest.raises(validate.CopyError):
        validate.emit_sql(f, c, "'; DROP")
    c["channels"]["threads"]["card"] = "속보"
    with pytest.raises(validate.CopyError):
        validate.emit_sql(f, c, "a" * 40)


@pytest.mark.parametrize(("topic", "edit", "want"), [
    ("fx_flip", lambda c: c.update(extra=1), "키 불일치"),
    ("fx_flip", lambda c: c["scenes"].pop(), "scenes"),
    ("fx_flip", lambda c: c["scenes"][1].update(screen="{R_LEV} 손실"), "없는 자리표시"),
    ("fx_flip", lambda c: c["scenes"][1].update(screen="{R_USD 손실"), "중괄호"),
    ("fx_flip", lambda c: c["channels"]["youtube"].update(title="차이는 {DIFF} 였다"), "제목 숫자"),
    ("fx_flip", lambda c: c["channels"]["threads"].update(text="짧다? {BASIS} 투자 참고용 정보이며 투자 권유가 아닙니다"), "threads.text"),
    ("fx_flip", lambda c: c["channels"]["facebook"].update(caption="{BASIS} 면책이 없는 본문입니다"), "면책"),
    ("ant_talk", lambda c: c["channels"]["facebook"].update(caption="#주식 투자 참고용 정보이며 투자 권유가 아닙니다"), "링크"),
    ("ant_talk", lambda c: c["scenes"][4].update(screen="며칠째인가요 😂"), "그릴 수 없는"),
    ("ant_talk", lambda c: c["scenes"][0].update(narration="응"), "scenes"),
    ("ant_talk", lambda c: c["scenes"][0]["lines"][0].update(text=None), "빈 값"),
])
def test_structure_rules(topic, edit, want):
    e = errors(topic, edit)
    assert any(want in x for x in e), e


def test_double_claim_must_match_numbers():
    def edit(c):
        c["scenes"][3].update(screen="손실이 두 배, 원화 {R_KRW}")
    f, c = sample("fx_flip")
    edit(c)
    assert validate.validate(f, c) == []
    assert any("두 배" in x for x in validate.validate(f | {"r_krw": -9.0}, c))


@pytest.mark.parametrize("junk", [None, [], "x", {"schema": 1}, {"scenes": 3}])
def test_garbage_never_raises(junk):
    f, _ = sample("fx_flip")
    assert validate.validate(f, junk)


def test_cli_runs_without_third_party(tmp_path):
    """예약 작업 환경: 설치 없이(-S 로 site-packages 차단) 동작한다."""
    f, c = sample("lev_gap")
    (tmp_path / "F.json").write_text(json.dumps(f), encoding="utf-8")
    (tmp_path / "C.json").write_text(json.dumps(c), encoding="utf-8")
    cmd = [sys.executable, "-S", "-m", "feebiz.validate", "--facts", str(tmp_path / "F.json"), "--copy",
           str(tmp_path / "C.json")]
    root = config.PKG_DIR.parent
    r = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == "" and "[feebiz:validate] v1.0.0 시작" in r.stderr
    (tmp_path / "C.json").write_text("{", encoding="utf-8")
    assert subprocess.run(cmd, cwd=root, capture_output=True).returncode == 2


def test_task_version_in_doc():
    text = (config.PKG_DIR / "docs" / "weekly_copy_task.md").read_text(encoding="utf-8")
    assert f"TASK_VERSION: {config.TASK_VERSION}\n" in text
