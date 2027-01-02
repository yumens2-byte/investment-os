"""feebiz/policy.py — 문구 금칙 규칙 (DN2027_0156). 표준 라이브러리만 사용한다.

NUNA 의 공통 금칙어(gen.nuna_weekly.policy)를 그대로 불러 쓰고 feebiz 규칙만 더한다.
한 글자씩 띄우거나 기호를 끼운 우회 표기도 잡는다.
"""
from __future__ import annotations

import re
import unicodedata

from gen.nuna_weekly import policy as nuna_policy

VERSION = "1.0.0"

_ZERO_WIDTH = re.compile(r"[\u00ad\u200b-\u200f\u2060\ufeff]")
_GAP = r"[\s.,·\-_*~/|]*"


def _spaced(word: str) -> str:
    """붙여 쓴 형태 또는 첫 글자가 단어 첫머리이면서 사이를 띄운 형태('정보 장기'는 '보장'이 아니다)."""
    return f"{re.escape(word)}|(?<![가-힣]){_GAP.join(re.escape(c) for c in word)}"


# 글자 사이에 공백·기호를 넣어도 잡는 단어 (활용형은 어간으로 처리)
_BLOCK_WORDS = (
    # 권유·매매 시점·목표가·보장
    "추천", "목표가", "목표주가", "적정주가", "보장", "매수타이밍", "매도타이밍", "매수시점", "매도시점", "매수기회",
    "진입시점", "손절가", "익절가", "줍줍", "몰빵", "풀매수", "리딩방", "종목상담", "원금회복", "급등주", "대박주",
    # 자살·자해
    "자살", "투신", "극단적선택", "극단선택", "목숨을끊", "뛰어내리", "뛰어내려", "뛰어내릴", "죽고싶", "번개탄",
    # 비하
    "개돼지", "흑우", "병신", "멍청", "한심한", "바보",
    # 과장 표지
    "긴급", "속보", "충격단독",
    # 실명 인물(조롱 소재 금지 — 이름 자체를 쓰지 않는다)
    "머스크", "젠슨", "버핏", "트럼프", "파월", "돈나무", "캐시우드",
)
PATTERNS: tuple[re.Pattern[str], ...] = tuple(re.compile(_spaced(w), re.IGNORECASE) for w in _BLOCK_WORDS) + tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"(?<![투혼])자해", r"(?<!보)호구", r"한강", r"(?<![가-힣])한[\s.·\-_*]+강(?=물|에|으로|가|이|행|뷰|다리|대교|[^가-힣]|$)",
        r"(매수|매도)\s*(하|해|할|각|가자|권)", r"(사|팔|담|들어가|올라타)\s*(세요|십시오|시길|야\s*(한|합|할|돼|됩))",
        r"(사|담아|팔아|들어가|버텨|존버해)\s*(두세요|보세요|야죠)", r"(?<!부)담(으세요|아라|자)",
        r"(꼭|지금)\s*(사(세|라|야|두|자|면)|팔(아|자|면|세)|담(으|아|자)|들어가|이\s*기회|이\s*바닥)", r"팔지\s*마", r"사지\s*마",
        r"(?<![가-힣])(사라|팔아라)(?![졌지진질짐])", r"(오를|내릴|떨어질|폭등할|폭락할|반등할)\s*(것|겁|거|예정|수밖에|전망|차례)",
        r"(반드시|무조건|확실히|100%)", r"\b(buy|sell)\b",
    ))
_LINKISH = re.compile(r"[#@]")


def normalize(text: str) -> str:
    return _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text or ""))


def find_forbidden(text: str) -> list[str]:
    t = normalize(text)
    hits = list(nuna_policy.find_forbidden(t))
    hits += [m.group(0) for p in PATTERNS for m in p.finditer(t)]
    return sorted(set(hits))


def find_links(text: str) -> list[str]:
    """링크·멘션·해시태그 — 태그는 코드가 붙이므로 원고에 쓰지 않는다."""
    t = normalize(text)
    return sorted(set(nuna_policy.find_links(t)) | set(_LINKISH.findall(t)))


def has_disclaimer(text: str) -> bool:
    return nuna_policy.has_disclaimer(text)
