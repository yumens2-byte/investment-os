"""feebiz/validate.py — 원고 검사와 저장 문장 생성 (DN2027_0156). 표준 라이브러리만 사용한다.

예약 작업(Claude)과 GitHub weekly 가 같은 검사를 쓴다.

    python3 -m feebiz.validate --facts F.json --copy C.json               검사만
    python3 -m feebiz.validate --facts F.json --copy C.json --emit-sql    통과하면 INSERT 1문장을 표준출력에 쓴다

종료코드 0 = 통과 · 1 = 검사 실패 · 2 = 입력 파일 오류. 시작 로그와 오류는 표준에러로 나간다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from . import config, policy, topics

VERSION = "1.0.0"

_TOKEN = re.compile(r"\{([A-Z0-9_]+)\}")
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
# 화면 글꼴로 그릴 수 있는 문자만 허용한다(이모지 불가)
_SCREEN_OK = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ\x20-\x7e·…“”‘’→–—\n]*")
_SHA = re.compile(r"[0-9a-f]{7,40}")
_EPISODE = re.compile(r"feebiz-\d{8}-(fx_flip|lev_gap|ant_talk)")
_HANGUL_PCT = re.compile(r"[영공일이삼사오육륙칠팔구십백천만점]+\s*(퍼센트|프로(?![가-힣])|%)")
_NUM_OK = {  # 숫자 소재에서 직접 써도 되는 숫자
    "fx_flip": re.compile(r"(?<![\d.])(1달러|3배(?=\s*(레버리지|상품|ETF)))"),
    "lev_gap": re.compile(r"(?<![\d.])3배"),
}
_TALK_NUM_OK = re.compile(r"(?<![\d.,])\d{1,3}\s*(년|개월|달|주|일|시간|시|분|번|층|명|살)")
_DOUBLE = re.compile(r"(두|2)\s*배")
CHANNEL_FIELDS = {"youtube": ("title", "description"), "instagram": ("caption", "cover"),
                  "facebook": ("title", "caption"), "threads": ("text", "card")}
_ONE_LINE = {("youtube", "title"), ("facebook", "title"), ("instagram", "cover"), ("threads", "card")}
_BODIES = (("youtube", "description"), ("instagram", "caption"), ("facebook", "caption"), ("threads", "text"))


class CopyError(ValueError):
    """원고 검사 실패. errors 에 이유 목록."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def substitute(text: str, values: Mapping[str, str]) -> str:
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text))


def canonical(copy: Mapping[str, Any]) -> str:
    return json.dumps(copy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def copy_sha256(copy: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(copy).encode("utf-8")).hexdigest()


def walk(copy: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """(위치, 문자열) — 원고의 모든 사람이 읽는 글."""
    for s in copy["scenes"]:
        yield f"scenes.{s['id']}.narration", s["narration"]
        if "screen" in s:
            yield f"scenes.{s['id']}.screen", s["screen"]
        for i, ln in enumerate(s.get("lines", [])):
            yield f"scenes.{s['id']}.lines[{i}].speaker", ln["speaker"]
            yield f"scenes.{s['id']}.lines[{i}].text", ln["text"]
    for p, fields in CHANNEL_FIELDS.items():
        for f in fields:
            yield f"channels.{p}.{f}", copy["channels"][p][f]


def _keys(obj: Any, want: set[str], where: str, errors: list[str]) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{where}: 객체가 아님")
        return False
    if set(obj) != want:
        errors.append(f"{where}: 키 불일치 — 필요 {sorted(want)}, 실제 {sorted(map(str, obj))}")
        return False
    return True


def _check_shape(copy: Any, topic: str) -> list[str]:
    err: list[str] = []
    if not _keys(copy, {"schema", "episode_id", "topic", "scenes", "channels"}, "copy", err):
        return err
    if copy["schema"] != 1:
        err.append("schema: 1 이어야 함")
    scenes = copy["scenes"]
    if not isinstance(scenes, list) or [s.get("id") if isinstance(s, dict) else None for s in scenes] != list(
            config.SCENE_IDS):
        return err + [f"scenes: 순서대로 {list(config.SCENE_IDS)} 5개여야 함"]
    for s in scenes:
        body = "lines" if topic == "ant_talk" and s["id"] != "ask" else "screen"
        if not _keys(s, {"id", "narration", body}, f"scenes.{s['id']}", err):
            continue
        if body == "lines":
            lines = s["lines"]
            if not isinstance(lines, list) or not 1 <= len(lines) <= config.TALK_LINES_MAX:
                err.append(f"scenes.{s['id']}.lines: 1~{config.TALK_LINES_MAX}개")
                continue
            for i, ln in enumerate(lines):
                _keys(ln, {"speaker", "text"}, f"scenes.{s['id']}.lines[{i}]", err)
    if _keys(copy["channels"], set(CHANNEL_FIELDS), "channels", err):
        for p, fields in CHANNEL_FIELDS.items():
            _keys(copy["channels"][p], set(fields), f"channels.{p}", err)
    if err:
        return err
    for where, text in walk(copy):
        if not isinstance(text, str) or not text.strip():
            err.append(f"{where}: 빈 값이거나 문자열이 아님")
        elif _CONTROL.search(text) or text != text.strip():
            err.append(f"{where}: 제어문자 또는 앞뒤 공백")
    return err


def _raw_numbers(text: str, topic: str) -> list[str]:
    """자리표시 밖에 직접 쓴 숫자."""
    t = _TOKEN.sub(" ", policy.normalize(text))
    bad = [m.group(0) for m in _HANGUL_PCT.finditer(t)]
    rest = (_TALK_NUM_OK if topic == "ant_talk" else _NUM_OK[topic]).sub(" ", t)
    return bad + re.findall(r"\d[\d.,]*", rest)


def _length(where: str, text: str, lo: int, hi: int) -> list[str]:
    n = len(text)
    return [] if lo <= n <= hi else [f"{where}: {n}자 — 허용 {lo}~{hi}자"]


def _check_lengths(copy: Mapping[str, Any], show: Mapping[str, str], spoken: Mapping[str, str]) -> list[str]:
    err: list[str] = []
    total = 0
    for s in copy["scenes"]:
        sid = s["id"]
        n = substitute(s["narration"], spoken)
        total += len(n)
        err += _length(f"scenes.{sid}.narration", n, 2, config.NARRATION_MAX[sid])
        if "screen" in s:
            err += _length(f"scenes.{sid}.screen", substitute(s["screen"], show), 2, config.SCREEN_MAX[sid])
        for ln in s.get("lines", []):
            err += _length(f"scenes.{sid}.speaker", ln["speaker"], 1, config.TALK_SPEAKER_MAX)
            err += _length(f"scenes.{sid}.text", ln["text"], 1, config.TALK_TEXT_MAX)
    if total > config.NARRATION_TOTAL[1]:
        err.append(f"narration 합계: {total}자 — 최대 {config.NARRATION_TOTAL[1]}자")
    ch = {p: {f: substitute(t, show) for f, t in v.items()} for p, v in copy["channels"].items()}
    err += _length("youtube.title", ch["youtube"]["title"], 5, config.YT_TITLE_MAX)
    err += _length("youtube.description", ch["youtube"]["description"], 20, config.YT_DESC_MAX)
    err += _length("instagram 첫 줄", ch["instagram"]["caption"].split("\n")[0], 4, config.IG_FIRST_LINE_MAX)
    err += _length("instagram.caption", ch["instagram"]["caption"], 20, config.IG_CAPTION_MAX)
    err += _length("instagram.cover", ch["instagram"]["cover"], 2, config.IG_COVER_MAX)
    err += _length("facebook.title", ch["facebook"]["title"], 5, config.FB_TITLE_MAX)
    err += _length("facebook.caption", ch["facebook"]["caption"], 20, config.FB_CAPTION_MAX)
    err += _length("threads.text", ch["threads"]["text"], 0, config.THREADS_RANGE[1])
    err += _length("threads.card", ch["threads"]["card"], 2, config.THREADS_CARD_MAX)
    return err


def longest_values(facts: Mapping[str, Any], spoken: bool = False) -> dict[str, str]:
    """자리표시별로 실제 값과 가상의 가장 긴 값 중 긴 쪽."""
    real = topics.display_values(facts, spoken)
    worst = topics.display_values(topics.longest_facts(facts["topic"]), spoken)
    return {k: max(real[k], worst[k], key=len) for k in real}


def validate(facts: Mapping[str, Any], copy: Any) -> list[str]:
    """오류 목록(빈 목록 = 통과)."""
    topic = facts.get("topic")
    if topic not in config.TOPICS or not _EPISODE.fullmatch(str(facts.get("episode_id"))):
        return ["facts: episode_id 또는 topic 이 올바르지 않음"]
    err = _check_shape(copy, topic)
    if err:
        return err
    if copy["episode_id"] != facts["episode_id"] or copy["topic"] != topic:
        return ["episode_id 또는 topic 이 facts 와 다름"]
    show, spoken = topics.display_values(facts), topics.display_values(facts, spoken=True)
    screens: set[str] = set()
    voices: set[str] = set()
    for where, text in walk(copy):
        unknown = tokens(text) - set(show)
        if unknown:
            err.append(f"{where}: 없는 자리표시 {sorted(unknown)}")
        if re.search(r"[{}]", _TOKEN.sub("", text)):
            err.append(f"{where}: 짝이 맞지 않는 중괄호")
        raw = _raw_numbers(text, topic)
        if raw:
            err.append(f"{where}: 숫자를 직접 씀 {raw} — 자리표시를 사용")
        full = substitute(text, show)
        for kind, hits in (("금칙어", policy.find_forbidden(full)), ("링크·태그", policy.find_links(full))):
            if hits:
                err.append(f"{where}: {kind} {hits}")
        on_screen = where.startswith("scenes.") or where in ("channels.instagram.cover", "channels.threads.card")
        if on_screen and not _SCREEN_OK.fullmatch(text):
            err.append(f"{where}: 화면에 그릴 수 없는 문자")
        if where.startswith("scenes."):
            (voices if where.endswith("narration") else screens).update(tokens(text))
            if "\n" in text:
                err.append(f"{where}: 줄바꿈 불가")
        if topic == "fx_flip" and _DOUBLE.search(full):
            ratio = facts["r_krw"] / facts["r_usd"] if facts["r_usd"] else 0
            if not 1.8 <= ratio <= 2.2:
                err.append(f"{where}: '두 배' 표현이 계산값과 맞지 않음")
    if err:
        return err

    for name in topics.required_numbers(topic):
        if name not in screens or name not in voices:
            err.append(f"scenes: {{{name}}} 이 화면과 음성에 모두 있어야 함")
    ch = copy["channels"]
    heads = {"youtube.title": ch["youtube"]["title"], "facebook.title": ch["facebook"]["title"],
             "instagram 첫 줄": ch["instagram"]["caption"].split("\n")[0], "instagram.cover": ch["instagram"]["cover"],
             "threads.card": ch["threads"]["card"]}
    numeric = {k for k in show if k not in ("SYMBOL", "BASE_SYMBOL", "PERIOD", "ASOF", "BASIS")}
    for where, text in heads.items():
        # 낚시 방지: 제목 숫자는 대본과 화면에도 있어야 한다
        missing = (tokens(text) & numeric) - (screens & voices)
        if missing:
            err.append(f"{where}: 제목 숫자가 대본과 화면에 없음 {sorted(missing)}")
    for p, f in _ONE_LINE:
        if "\n" in ch[p][f]:
            err.append(f"{p}.{f}: 한 줄이어야 함")
    for p, f in _BODIES:
        if not policy.has_disclaimer(ch[p][f]):
            err.append(f"{p}.{f}: 면책 문구 없음 — '{config.DISCLAIMER}'")
        if topic in config.NUMBER_TOPICS and "BASIS" not in tokens(ch[p][f]):
            err.append(f"{p}.{f}: {{BASIS}}(기간·기준일·배당 표기) 없음")
    if ch["threads"]["text"].count("?") != 1:
        err.append("threads.text: 질문은 정확히 1개")

    err += _check_lengths(copy, longest_values(facts), longest_values(facts, spoken=True))
    said = sum(len(substitute(s["narration"], spoken)) for s in copy["scenes"])
    if said < config.NARRATION_TOTAL[0]:
        err.append(f"narration 합계: {said}자 — 최소 {config.NARRATION_TOTAL[0]}자")
    at = 0
    for (sid, start, _), s in zip(config.SCENES, copy["scenes"], strict=True):
        gap = at / max(said, 1) * config.VOICE_MAX_SEC - start
        if abs(gap) > config.NARRATION_DRIFT_SEC:
            err.append(f"scenes.{sid}: 말이 장면보다 {abs(gap):.1f}초 {'늦음' if gap > 0 else '빠름'} — 앞 장면 길이 조정")
        at += len(substitute(s["narration"], spoken))
    err += _length("threads.text", substitute(ch["threads"]["text"], show), config.THREADS_RANGE[0],
                   config.THREADS_RANGE[1])
    return list(dict.fromkeys(err))


def check(facts: Mapping[str, Any], copy: Any) -> None:
    errors = validate(facts, copy)
    if errors:
        raise CopyError(errors)


def _dollar(text: str) -> str:
    """달러 인용 — 본문과 충돌하지 않는 태그를 고른다."""
    for i in range(100):
        tag = f"$fbz{i}$"
        if tag not in text:
            return f"{tag}{text}{tag}"
    raise CopyError(["SQL 인용 태그를 만들 수 없음"])


def emit_sql(facts: Mapping[str, Any], copy: Mapping[str, Any], repo_sha: str) -> str:
    """feebiz_copies INSERT 1문장. 검사를 통과한 원고만 만든다."""
    check(facts, copy)
    if not _SHA.fullmatch(repo_sha or ""):
        raise CopyError(["repo_sha 형식 오류"])
    return ("INSERT INTO public.feebiz_copies (episode_id, copy_json, copy_sha256, task_version, repo_sha) VALUES ("
            f"'{copy['episode_id']}', {_dollar(canonical(copy))}::jsonb, '{copy_sha256(copy)}', "
            f"'{config.TASK_VERSION}', '{repo_sha}');")


def _repo_sha() -> str:
    r = subprocess.run(["git", "-C", str(config.PKG_DIR), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="feebiz 원고 검사")
    ap.add_argument("--facts", required=True, type=Path)
    ap.add_argument("--copy", required=True, type=Path)
    ap.add_argument("--emit-sql", action="store_true")
    a = ap.parse_args(argv)
    print(f"[feebiz:validate] v{VERSION} 시작 (TASK_VERSION {config.TASK_VERSION})", file=sys.stderr)
    try:
        facts = json.loads(a.facts.read_text(encoding="utf-8"))
        copy = json.loads(a.copy.read_text(encoding="utf-8"))
        errors = validate(facts, copy)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"입력 오류: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if errors:
        for e in errors:
            print(f"- {e}", file=sys.stderr)
        print(f"검사 실패 {len(errors)}건", file=sys.stderr)
        return 1
    print("검사 통과", file=sys.stderr)
    if a.emit_sql:
        try:
            print(emit_sql(facts, copy, _repo_sha()))
        except CopyError as e:
            print(f"저장 문장 생성 실패: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
