"""feebiz/channels.py — 4채널 문구 조립과 Zernio v2 요청 본문 (DN2027_0156).

원고에는 해시태그·출처 답글이 없다. 태그와 AI 표시는 여기서 붙인다.
본문 필드는 2027-01-02 공식 문서에서 확인한 이름만 쓴다(모르는 필드는 400).
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from . import config, render, topics
from .validate import substitute

VERSION = "1.0.0"


class ChannelError(ValueError):
    """요청 본문을 만들 수 없음."""


def idempotency_key(episode_id: str, platform: str) -> str:
    """회차+채널에서 항상 같은 값. 재실행해도 새 게시물이 생기지 않는다."""
    return "feebiz-" + hashlib.sha256(f"{episode_id}|{platform}".encode()).hexdigest()[:40]


def _tags(facts: Mapping[str, Any]) -> list[str]:
    return [*config.COMMON_TAGS, str(facts.get("symbol") or config.TALK_TAG)]


def _hash(tags: list[str]) -> str:
    return " ".join(f"#{t}" for t in tags)


def source_reply(facts: Mapping[str, Any]) -> str:
    """Threads 첫 답글. 수치가 없는 소재는 빈 문자열."""
    if facts["topic"] not in config.NUMBER_TOPICS:
        return ""
    calc = ("원화 수익률 = (1 + 달러 수익률) × 기준일 환율 ÷ 시작 환율 - 1" if facts["topic"] == "fx_flip"
            else "단순 3배 = 기초 ETF 기간 수익률 × 3")
    return (f"출처: {render.source_text(facts)}\n기간: {facts['base_date']} 종가 → {facts['asof']} 종가\n"
            f"계산: {calc}\n배당은 반영하지 않았습니다.")


def texts(facts: Mapping[str, Any], copy: Mapping[str, Any], pub: date) -> dict[str, dict[str, str]]:
    """채널별 최종 문구(사람이 보는 그대로). 미리보기와 요청 본문이 같은 값을 쓴다."""
    v = topics.display_values(facts)
    ch = {p: {k: substitute(t, v) for k, t in d.items()} for p, d in copy["channels"].items()}
    tags = _tags(facts)
    out = {
        "youtube": {"title": ch["youtube"]["title"], "body": f"{ch['youtube']['description']}\n\n{_hash(tags)}"},
        "instagram": {"title": "", "body": f"{ch['instagram']['caption']}\n\n{_hash([*tags, *config.IG_EXTRA_TAGS])}"},
        "facebook": {"title": ch["facebook"]["title"],
                     "body": f"{ch['facebook']['caption']}\n\n{_hash(list(config.COMMON_TAGS))}"},
        "threads": {"title": "", "body": ch["threads"]["text"], "topic_tag": topics.topic_tag(pub, facts["topic"]),
                    "first_comment": source_reply(facts)},
    }
    if len(out["threads"]["body"]) > config.THREADS_PLATFORM_MAX:
        raise ChannelError("Threads 본문이 500자를 넘음")
    return out


def build_post(platform: str, facts: Mapping[str, Any], copy: Mapping[str, Any], media: Mapping[str, Any],
               scheduled: datetime, account_id: str) -> dict[str, Any]:
    """POST /posts 본문 — 채널 1개. 즉시 게시 필드는 만들지 않는다."""
    t = texts(facts, copy, scheduled.date())[platform]
    alias = config.KEY_ALIAS[platform]
    try:
        url = media["card" if platform == "threads" else "video"][alias]
        options: dict[str, Any] = {
            "youtube": lambda: {"title": t["title"], "visibility": "public", "madeForKids": False,
                                "containsSyntheticMedia": True, "categoryId": "27", "tags": _tags(facts)},
            "instagram": lambda: {"shareToFeed": True, "isAiGenerated": True, "thumbnailUrl": media["cover"][alias]},
            "facebook": lambda: {"contentType": "reel", "title": t["title"], "isAiGenerated": True},
            "threads": lambda: {"topicTag": t["topic_tag"], "isAiGenerated": True}
            | ({"firstComment": t["first_comment"]} if t["first_comment"] else {}),
        }[platform]()
    except (KeyError, TypeError) as e:
        raise ChannelError(f"{platform} 미디어 URL 없음: {e}") from None
    if not str(url).startswith("https://"):
        raise ChannelError(f"{platform} 미디어 URL 형식 오류")
    return {"content": t["body"],
            "mediaItems": [{"type": "image" if platform == "threads" else "video", "url": url}],
            "platforms": [{"platform": platform, "accountId": account_id, "platformOptions": options}],
            "scheduledFor": scheduled.isoformat(), "timezone": config.TIMEZONE}
