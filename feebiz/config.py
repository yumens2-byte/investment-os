"""feebiz/config.py — 운영 상수 단일 출처 (DN2027_0156). 표준 라이브러리만 사용한다.

운영값은 환경변수·Variable 로 바꾸지 않는다. 바꾸려면 PR 을 올린다.
비밀값은 여기서 읽지 않는다(gen/nuna_weekly/secret_env.py 담당).
"""
from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from gen.nuna_weekly.config import DISCLAIMER as _NUNA_DISCLAIMER

VERSION = "1.1.0"

KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")

PKG_DIR = Path(__file__).resolve().parent
OUT_ROOT = PKG_DIR / "out"
FIXTURES = PKG_DIR / "fixtures"

DISCLAIMER = _NUNA_DISCLAIMER
TASK_VERSION = "1.1.0"                 # docs/weekly_copy_task.md 의 TASK_VERSION 과 같아야 한다

# ── 소재·일정 (요일 고정) ──────────────────────────────────────────
TOPICS: tuple[str, ...] = ("fx_flip", "lev_gap", "ant_talk")
TOPIC_DAY_OFFSET = {"fx_flip": 1, "lev_gap": 3, "ant_talk": 5}   # 월요일 기준 화·목·토
NUMBER_TOPICS = frozenset({"fx_flip", "lev_gap"})
PUBLISH_HOUR_KST, PUBLISH_MINUTE_KST = 21, 10
TIMEZONE = "Asia/Seoul"
MIN_LEAD_MIN = 20                      # 이보다 적게 남으면 요청하지 않는다(v2 는 과거 시각이면 즉시 게시)

# ── 발행 조건 (4주 뒤 조정) ────────────────────────────────────────
FX_FLIP_MIN_DIFF = 3.0                 # %p
LEV_GAP_MIN_DIFF = 5.0                 # %p

# ── 시세 ──────────────────────────────────────────────────────────
FX_SYMBOL = "KRW=X"
CANDIDATES: tuple[str, ...] = ("SOXL", "SCHD", "TQQQ", "NVDA", "TSLA", "AAPL",
                               "MSFT", "GOOGL", "AMZN", "META", "PLTR", "QQQ", "SPY", "IONQ")
LEV_SYMBOL, LEV_BASE_SYMBOL, LEV_MULTIPLE = "SOXL", "SOXX", 3
MAX_STALE_DAYS = 5                     # 기준일이 오늘(KST)보다 이만큼 넘게 오래되면 중단
FX_SANE_RANGE = (700.0, 2500.0)
MIN_YTD_SESSIONS = 5                   # 연초 거래일이 이보다 적으면 최근 1년
BASE_MAX_GAP_DAYS = 10                 # 기준 시작일이 목표일에서 이보다 멀면 오류
RECENT_SYMBOL_WEEKS = 4
SOURCE_TEXT = "Yahoo Finance 종가"

# ── 비용 상한 (STD-COST-04, D6) ────────────────────────────────────
BUDGET_EPISODE_KRW = 50
BUDGET_MONTH_KRW = 500
TTS_MODEL = "gemini-3.8-flash-tts"
TTS_VOICE = "Kore"
TTS_STYLE = "친근하고 또렷한 한국어, 빠르지만 과장하지 않는 말투"
PRICE_TTS_IN_PER_MTOK = 0.5            # NUNA 와 같은 값
PRICE_TTS_OUT_PER_MTOK = 18.0          # 2027-01-01 부터 (이전 9.0)
TTS_TOKENS_PER_SEC = 25
TTS_EST_SECONDS = 30                   # 호출 전 추정은 24초 영상보다 길게 잡는다
FX_FALLBACK = 1500.0

# ── 영상 규격 ─────────────────────────────────────────────────────
VIDEO_W, VIDEO_H, VIDEO_FPS, VIDEO_SEC = 1080, 1920, 30, 24
SCENES: tuple[tuple[str, int, int], ...] = (
    ("hook", 0, 2), ("turn", 2, 8), ("reason", 8, 17), ("result", 17, 21), ("ask", 21, 24))
SCENE_IDS = tuple(s[0] for s in SCENES)
# 쇼츠·릴스 UI 가 가리는 영역을 뺀 글자 허용 상자 (x0, y0, x1, y1)
SAFE_BOX = (70, 220, 950, 1500)
CARD_SIZE = (1080, 1350)
VOICE_MAX_SEC = 23.6
VOICE_MAX_ATEMPO = 1.15
VOICE_MIN_ATEMPO = 0.88                # 말이 일찍 끝나면 이만큼까지만 늦춘다

# ── 원고 길이(내부 기준) — 자리표시를 대입한 뒤의 글자수 ───────────
SCREEN_MAX = {"hook": 34, "turn": 40, "reason": 44, "result": 36, "ask": 34}
NARRATION_MAX = {"hook": 20, "turn": 54, "reason": 54, "result": 34, "ask": 24}
NARRATION_TOTAL = (115, 150)
NARRATION_DRIFT_SEC = 2.5              # 말과 장면 전환의 허용 어긋남
TALK_TEXT_MAX = 26
TALK_SPEAKER_MAX = 6
TALK_LINES_MAX = 2
YT_TITLE_MAX = 40
YT_DESC_MAX = 500
IG_FIRST_LINE_MAX = 30
IG_CAPTION_MAX = 300
IG_COVER_MAX = 30
FB_TITLE_MAX = 40
FB_CAPTION_MAX = 200
THREADS_RANGE = (120, 250)
THREADS_CARD_MAX = 44
THREADS_PLATFORM_MAX = 500

# ── 채널 ──────────────────────────────────────────────────────────
PLATFORMS: tuple[str, ...] = ("youtube", "instagram", "facebook", "threads")
KEY_ALIAS = {"instagram": "main", "threads": "main", "youtube": "sub", "facebook": "sub"}
ZERNIO_KEY_ENV = {"main": "ZERNIO_API_KEY", "sub": "ZERNIO_API_SUB_KEY"}
ACCOUNT_ENV = {"instagram": "NUNA_INSTAGRAM_ACCOUNT_ID", "threads": "NUNA_THREADS_ACCOUNT_ID",
               "youtube": "NUNA_YOUTUBE_ACCOUNT_ID", "facebook": "NUNA_FACEBOOK_ACCOUNT_ID"}
ZERNIO_BASE = "https://api.zernio.com/v2"
ZERNIO_TIMEOUT_SEC = 60
COMMON_TAGS = ("미국주식", "서학개미")
IG_CTA = {"fx_flip": "환전 전에 저장해 두세요", "lev_gap": "다시 볼 수 있게 저장해 두세요",
          "ant_talk": "다시 볼 수 있게 저장해 두세요"}
IG_EXTRA_TAGS = ("재테크", "주식공부")
TALK_TAG = "주식공감"                  # 종목이 없는 소재의 세 번째 태그
THREADS_TOPIC_TAGS = ("미국주식", "미국증시")   # 회차마다 번갈아 사용

VALIDATION_RETRIES = 2                 # 사전 검사만. 예약 요청은 재시도하지 않는다

# ── 예약 실행이 dry_run 이어도 수행하는 동작 (README '모드 예외') ──
GUARD_CANCEL_ENABLED = True            # 예약 취소와 재확인 기록(안전 방향 동작)
RECHECK_MISS_WINDOW_H = 120            # 이 시간 안에 재확인 없이 나간 회차를 알린다(목요일 누락을 다음 화요일에 잡는 폭)
YT_EARLY_UPLOAD_MIN = 15               # YouTube 는 예약 시각보다 이만큼 먼저 올라가 취소해도 남는다(Zernio delete-post 문서)
METRICS_RECORD_ENABLED = True          # 이미 발행된 대상이 있을 때만 성과를 읽고 기록

# ── 성과 ──────────────────────────────────────────────────────────
CHECKPOINTS_H = (24, 72, 168)
CHECKPOINT_TOLERANCE_H = 12            # 이보다 늦으면 그 시점 값으로 적지 않는다
METRIC_KEYS = ("views", "reach", "likes", "comments", "shares", "saves")
METRICS_BATCH = 100
