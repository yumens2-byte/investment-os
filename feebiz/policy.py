"""feebiz/policy.py — 문구 금칙 규칙 (DN2027_0156). 표준 라이브러리만 사용한다.

NUNA 의 공통 금칙어(gen.nuna_weekly.policy)를 그대로 불러 쓰고 feebiz 규칙만 더한다.
한 글자씩 띄우거나 기호를 끼운 우회 표기도 잡는다.
"""
from __future__ import annotations

import re
import unicodedata

from gen.nuna_weekly import policy as nuna_policy

VERSION = "1.1.0"

_ZERO_WIDTH = re.compile(r"[\u00ad\u200b-\u200f\u2060\ufeff]")
_GAP = r"[\s.,·\-_*~/|+]*"


def _spaced(word: str) -> str:
    """붙여 쓴 형태 또는 첫 글자가 단어 첫머리이면서 사이를 띄운 형태('정보 장기'는 '보장'이 아니다)."""
    return f"{re.escape(word)}|(?<![가-힣]){_GAP.join(re.escape(c) for c in word)}"


# 글자 사이에 공백·기호를 넣어도 잡는 단어 (활용형은 어간으로 처리)
_BLOCK_WORDS = (
    # 권유·매매 시점·목표가·보장
    "추천", "목표가", "목표주가", "적정주가", "매수타이밍", "매도타이밍", "매수시점", "매도시점", "매수기회",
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
        rf"(?<!횡)보장|(?<![가-힣])보{_GAP}장(?!기)",        # '횡보장'은 시장 설명이다
        r"(?<![투혼])자해", r"(?<!보)호구", r"한강", r"(?<![가-힣])한[\s.·\-_*]+강(?=물|에|으로|가|이|행|뷰|다리|대교|[^가-힣]|$)",
        r"(매수|매도)\s*(하|해|할|각|가자|권)", r"(사|팔|담|들어가|올라타)\s*(세요|십시오|시길|야\s*(한|합|할|돼|됩))",
        r"(사|담아|팔아|들어가|버텨|존버해)\s*(두세요|보세요|야죠)", r"(?<!부)담(으세요|아라|자)",
        r"(꼭|지금)\s*(사(세|라|야|두|자|면)|팔(아|자|면|세)|담(으|아|자)|들어가|이\s*기회|이\s*바닥)", r"팔지\s*마", r"사지\s*마",
        r"(?<![가-힣])(사라|팔아라)(?![졌지진질짐])", r"(오를|내릴|떨어질|폭등할|폭락할|반등할)\s*(것|겁|거|예정|수밖에|전망|차례)",
        r"(반드시|무조건|확실히|100%)", r"\b(buy|sell)\b",
        r"(?<![가-힣])(?<!밥\s)(?<!옷\s)(?<![한두세네섯곱덟홉열물무\d]\s)(살|팔)\s*(때|타이밍|시점)", r"(사는|파는|매매|매수|매도|진입)\s*(타이밍|시점)",
        r"(?<![회의])(사면|팔면|담으면|매수하면|매도하면)\s*(됩|돼|된|되|좋|이득)",
        r"(매수|매도|매매|진입|투자)\s*적기", r"(매수|매도|진입)\s*(타임|찬스|포인트|구간|자리|신호)",
        r"(계속|곧|다시|앞으로|내일|다음\s*주|더)\s*(오릅|오른다|내립|내린다|떨어집|떨어진다|상승합|상승한다|하락합|하락한다)",
        r"(곧|조만간|이제|내일|앞으로|계속)\s*(반등|급등|급락|폭등|폭락)", r"(수익|이익)\s*확정|확정\s*(수익|이익)",
        r"(매수|매도)(는|은)\s*(지금|오늘|바로)", r"(?<!에\s)(들어갈|담을|나갈)\s*(때|타이밍|시점|자리)", r"(?<![가-힣])사\s*(두면|모으면)", r"모아\s*가(세요|면|자|야)",
        r"(카톡|카카오톡|텔레그램|텔레|오픈|단톡)\s*(채팅)?\s*방",
    ))
_LINKISH = re.compile(r"[#@]|(?<![\w.])[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?"
                      r"|[\w-]+\.(?:com|net|org|io|kr|co|me|ly|gg|link|xyz|shop|site)(?![a-z0-9])", re.IGNORECASE | re.ASCII)
_LINK_KO = re.compile(r"[가-힣]+\.(?:com|net|org|io|kr|co|me|ly|link|xyz|shop|site)(?![A-Za-z0-9])", re.IGNORECASE)

# ── 한글로 쓴 수치 ──
_SINO = "영공일이삼사오육륙칠팔구십백천만억조"
_NATIVE = "(?:열|스물|스무|서른|마흔|쉰|예순|일흔|여든|아흔)?\\s?(?:한|하나|두|둘|세|셋|네|넷|다섯|여섯|일곱|여덟|아홉)|열|스물|스무|서른|마흔|쉰|예순|일흔|여든|아흔"
_PCT = r"(?:퍼센트|%|프로(?![가-힣])|프로(?=\s*(?:나|넘|이상|정도|손실|수익)))"
_TIMES = r"배(?![당경우열포송터신달치추워려운고])"
_PRODUCT = r"(?!\s*(?:짜리\s*)?(?:레버리지|상품|ETF))"
_RESULT = r"(?:로|나|를|쯤|정도)?\s*(?:벌(?!어[지진졌질])|잃|날렸|불었|불렸|먹었|올랐|뛰었|수익(?!률)|손실)"
WORD_NUMBERS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"(?<![가-힣])(?:[{_SINO}점]+|{_NATIVE})\s*{_PCT}", rf"[{_SINO}점]*[{_SINO}]점[{_SINO}]+\s*{_PCT}",
    rf"(?<![가-힣])(?!조원)[몇수]?[{_SINO}]*[십백천만억조]\s*(?:여\s*)?(?:원(?![가-힣])|원(?=을|이|의|도|은|어치|넘|손실|수익)|달러)",
    rf"(?:마이너스|플러스)\s*(?:[{_SINO}]+점[{_SINO}]+|[{_SINO}]{{2,}})",
    rf"(?<![가-힣])(?!이점이)[{_SINO}]+점[{_SINO}]+(?![가-힣])",
    r"반\s*토막|반의\s*반|절반(?:을|이|으로)?\s*(?:잃|날|사라|손실|줄)|따블|텐배거|갑절|곱절|(?<![가-힣])반이\s*(?:날아|사라|없어)",
    rf"[{_SINO}]+\s*쩜\s*[{_SINO}]+",
))
WORD_TIMES = re.compile(rf"(?<![가-힣])(?:{_NATIVE}|몇|수십|수백|[{_SINO}]*[십백천])\s*{_TIMES}{_PRODUCT}")
TIMES_RESULT = re.compile(rf"(?:\d|{_NATIVE})\s*배{_RESULT}")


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
    return sorted(set(nuna_policy.find_links(t)) | set(_LINKISH.findall(t)) | set(_LINK_KO.findall(t)))


def find_word_numbers(text: str) -> list[str]:
    """한글로 쓴 비율·금액·소수와 '반토막' 류. 배수(WORD_TIMES)는 소재마다 허용 범위가 달라 validate 가 본다."""
    return sorted({m.group(0).strip() for p in WORD_NUMBERS for m in p.finditer(text)})


def has_disclaimer(text: str) -> bool:
    return nuna_policy.has_disclaimer(text)
