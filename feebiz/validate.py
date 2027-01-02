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

VERSION = "1.1.0"

_TOKEN = re.compile(r"\{([A-Z0-9_]+)\}")
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
# 화면 글꼴로 그릴 수 있는 문자만 허용한다(이모지 불가)
_SCREEN_OK = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ\x20-\x7e·…“”‘’→–—\n]*")
_SHA = re.compile(r"[0-9a-f]{7,40}")
_EPISODE = re.compile(r"feebiz-\d{8}-(fx_flip|lev_gap|ant_talk)")
_NUM_OK = {  # 숫자 소재에서 직접 써도 되는 숫자
    "fx_flip": re.compile(r"(?<![\d.])(1달러|3배(?=\s*(레버리지|상품|ETF)))"),
    "lev_gap": re.compile(r"(?<![\d.])3배"),
}
_TALK_NUM_OK = re.compile(r"(?<![\d.,])(\d{1,3}\s*(년|개월|달|주|일|시간|시|분|번|층|명|살)|3배(?=\s*(레버리지|상품|ETF)))")
_DOUBLE = re.compile(r"(두|2)\s*배")
CHANNEL_FIELDS = {"youtube": ("title", "description"), "instagram": ("caption", "cover"),
                  "facebook": ("title", "caption"), "threads": ("text", "card")}
_ONE_LINE = {("youtube", "title"), ("facebook", "title"), ("instagram", "cover"), ("threads", "card")}
# 기간 표현: 계산 기간과 다르면 차단한다
_SAYS_YTD = re.compile(r"연초|새해\s*들어|올해?\s*들어|올해\s*초")
_SAYS_1Y = re.compile(r"(최근|지난)\s*(1|일|한)\s*(년|해)|(1|일)\s*년\s*(전|동안|간|새|사이|만)|한\s*해\s*동안|작년\s*이맘때")
# '달러'·'원화' 바로 뒤(조사·수익률·기준만 사이에 둔) 수치
_NEXT = r"\s*(?:수익률|기준|수익|손실|성적표?|계좌|환산)?(?:으?로|론)?(?:는|은|가|이|도|만)?\s*[:,]?\s*"
_SWAPPED = (re.compile(rf"달러{_NEXT}\{{R_KRW\}}"), re.compile(rf"원화{_NEXT}\{{R_USD\}}"))
_MAYBE_SWAPPED = (re.compile(r"달러(?:(?!원화|달러|[{}.,!?\n]).){0,14}\{R_KRW\}"),
                  re.compile(r"원화(?:(?!원화|달러|[{}.,!?\n]).){0,14}\{R_USD\}"))
# 손익 방향: 단정이면 차단, 부정·가정·의문이거나 명사로만 나오면 미리보기 경고
_GAIN = r"벌(?!어[지진졌질짐])|수익(?!률)|이익|플러스"
_LOSS = r"손실|잃|날렸|까먹|마이너스"
_GAIN_SURE = re.compile(r"벌(었|고|어들)|(수익|이익)(을|를)?\s*(냈|났|봤|올렸|냅)|(수익|이익|플러스)(이?(다|었|였|입니다|에요|예요)|\s*중|\s*$|\s*\{)")
_LOSS_SURE = re.compile(r"잃(었|고|은|습)|날렸|까먹|(손실|마이너스)((을)?\s*(봤|냈|났|입)|이?(다|었|였|입니다|에요|예요)|\s*중|\s*$|\s*\{)")
_HEDGE = re.compile(r"않|아니|아닌|못|없|다면|으면|하면|라면|줄\s*알|[을일]까|전부")
_MENTION = {"달러": "r_usd", "원화": "r_krw", "{R_USD}": "r_usd", "{R_KRW}": "r_krw", "{R_LEV}": "r_lev",
            "{R_BASE}": "r_base", "{R_3X}": "r_base"}
_MENTION_RE = re.compile("(" + "|".join(map(re.escape, _MENTION)) + ")")
# '원화 강세', '달러 가치'는 환율 이야기이지 그 통화의 수익률이 아니다 — 차단하지 않고 경고로 본다
_FX_TALK = re.compile(r"(?:원화|달러)(?=\s*(?:강세|약세|가치|환율)|(?:가|는|도)\s*(?:더\s*)?(?:약|강)[해하한])")
_CLAUSE = re.compile(r"(?<=[는은인]데)\s|(?<=지만)\s|(?<=고)\s|(?<=며)\s")
_DECAY = re.compile(r"깎|손해|줄(?!\s*(알|서|바꿈)|어든\s*(금액|원금|기준|돈))|녹(아|았|는|습)|갉아|까먹")
_BODIES = (("youtube", "description"), ("instagram", "caption"), ("facebook", "caption"), ("threads", "text"))


FIELD_MAX = 1000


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
    """원고·사실 JSON 의 내용 해시(키 순서와 무관)."""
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
        elif len(text) > FIELD_MAX:         # 정규식 검사 전에 길이를 먼저 막는다
            err.append(f"{where}: {len(text)}자 — 한 항목 최대 {FIELD_MAX}자")
        elif _CONTROL.search(text) or text != text.strip():
            err.append(f"{where}: 제어문자 또는 앞뒤 공백")
    return err


def raw_numbers(text: str, topic: str) -> list[str]:
    """자리표시 밖에 직접 쓴 수치(숫자·한글). fx_flip 의 '두 배'는 계산값과 따로 대조한다."""
    t = _TOKEN.sub(" ", policy.normalize(text))
    bad = policy.find_word_numbers(t)
    allowed = {"fx_flip": r"두\s*배", "lev_gap": r"세\s*배"}.get(topic, r"(?!)")
    bad += [m.group(0) for m in policy.WORD_TIMES.finditer(t) if not re.match(allowed, m.group(0).strip())]
    bad += [m.group(0) for m in policy.TIMES_RESULT.finditer(t)
            if not (topic == "fx_flip" and re.match(r"두\s*배", m.group(0)))]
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


def _clauses(text: str) -> Iterator[tuple[str, str | None, bool]]:
    """(조각, 가리키는 수치 이름, 불확실 여부). 통화가 나올 때마다 새 조각으로 나눈다."""
    for s in re.finditer(r"[^,.!?\n;]+[,.!?\n;]?", text):
        for clause in _CLAUSE.split(s.group(0)):
            parts = _MENTION_RE.split(clause)
            unsure = s.group(0).endswith("?") or bool(_HEDGE.search(clause))
            yield parts[0].rstrip(",.!;\n "), None, unsure
            for name, rest in zip(parts[1::2], parts[2::2], strict=True):
                # 바로 뒤에 수치가 오면 그 앞 말이 단정인지 보도록 표시를 남긴다
                yield rest.rstrip(",.!;\n "), _MENTION[name], unsure


def _meaning(facts: Mapping[str, Any], where: str, text: str) -> tuple[list[str], list[str]]:
    """기간·통화·손익 방향이 계산값과 맞는지 본다. (차단, 경고)"""
    err: list[str] = []
    warn: list[str] = []
    topic = facts["topic"]
    if topic not in config.NUMBER_TOPICS:
        return err, warn
    t = policy.normalize(text)
    other = _SAYS_YTD if facts["period_kind"] == "1y" else _SAYS_1Y
    hit = other.search(t)
    if hit:
        err.append(f"{where}: 기간 표현 '{hit.group(0)}' 이 계산 기간({facts['period_label']})과 다름")
    if any(p.search(t) for p in _SWAPPED):
        err.append(f"{where}: 통화와 자리표시가 어긋남 — 달러는 {{R_USD}}, 원화는 {{R_KRW}}")
    elif any(p.search(t) for p in _MAYBE_SWAPPED):
        warn.append(f"{where}: 통화와 자리표시가 어긋났을 수 있음")
    main = ("r_usd", "r_krw") if topic == "fx_flip" else ("r_lev", "r_base")
    for piece, name, unsure in _clauses(_FX_TALK.sub("환율", t)):
        values = [round(facts[k], 1) for k in ([name] if name in facts else main)]
        for word, sure, wrong in ((_GAIN, _GAIN_SURE, all(v <= 0 for v in values)),
                                  (_LOSS, _LOSS_SURE, all(v >= 0 for v in values))):
            if not wrong or not re.search(word, piece):
                continue
            certain = name in facts and not unsure and values[0] != 0 and sure.search(piece)
            (err if certain else warn).append(
                f"{where}: 손익 방향이 계산값({', '.join(f'{v:+.1f}%' for v in values)})과 "
                f"{'다름' if certain else '다를 수 있음'} — '{piece.strip()}'")
    if topic == "fx_flip":                  # 환율 설명 뒤의 손익 단정은 원화 수익률과 어긋나면 사람이 보게 한다
        for m in _FX_TALK.finditer(t):
            rest = re.split(r"[,.!?\n]", t[m.end():], maxsplit=1)[0]
            if (re.search(_GAIN, rest) and facts["r_krw"] <= 0) or (re.search(_LOSS, rest) and facts["r_krw"] >= 0):
                warn.append(f"{where}: 환율 설명의 손익 방향이 원화 수익률 {facts['r_krw']:+.1f}%와 다를 수 있음")
    if topic == "lev_gap" and facts.get("gap_direction") == "above":
        hit = _DECAY.search(t)
        if hit:
            err.append(f"{where}: 실제가 단순 3배보다 높은데 반대 방향 설명 '{hit.group(0)}'")
    return err, warn


def warnings(facts: Mapping[str, Any], copy: Mapping[str, Any]) -> list[str]:
    """차단하지 않지만 사람이 봐야 할 점. 검사를 통과한 원고에만 쓴다."""
    out = [w for where, text in walk(copy) for w in _meaning(facts, where, text)[1]]
    pub = str(facts["episode_id"]).split("-")[1][:4]
    if facts["topic"] in config.NUMBER_TOPICS and facts["asof"][:4] != pub:
        out += [f"{where}: 기준일이 작년인데 '올해·연초' 표현" for where, text in walk(copy) if _SAYS_YTD.search(text)]
    return list(dict.fromkeys(out))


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
        raw = raw_numbers(text, topic)
        if raw:
            err.append(f"{where}: 숫자를 직접 씀 {raw} — 자리표시를 사용")
        full = substitute(text, show)
        for kind, hits in (("금칙어", policy.find_forbidden(full)), ("링크·태그", policy.find_links(full))):
            if hits:
                err.append(f"{where}: {kind} {hits}")
        err += _meaning(facts, where, text)[0]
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
    numeric = {k for k in show if k not in ("SYMBOL", "BASE_SYMBOL", "PERIOD", "ASOF", "BASIS", "GAP_DIR")}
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
    if config.IG_CTA[topic] not in ch["instagram"]["caption"]:
        err.append(f"instagram.caption: 행동 유도 문구 없음 — '{config.IG_CTA[topic]}'")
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
    for w in warnings(facts, copy):
        print(f"경고(미리보기에 표시됨) {w}", file=sys.stderr)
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
