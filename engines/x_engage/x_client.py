"""X API 호출 — 투표 게시, 답글 게시, 투표 득표 조회.

publishers/x_publisher 와 같은 키(X_API_KEY 등)를 쓴다. 재시도는 하지 않는다
(중복 게시 방지 우선 — 실패는 원장 failed 로 남기고 사람이 판단).
"""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def _client():
    import tweepy

    keys = [os.getenv(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")]
    if not all(keys):
        raise RuntimeError("X API 키 미설정")
    return tweepy.Client(consumer_key=keys[0], consumer_secret=keys[1],
                         access_token=keys[2], access_token_secret=keys[3])


def post_poll(text: str, options: list[str], duration_minutes: int) -> str:
    resp = _client().create_tweet(text=text, poll_options=list(options),
                                  poll_duration_minutes=int(duration_minutes))
    return str(resp.data["id"])


def post_reply(text: str, reply_to_id: str) -> str:
    resp = _client().create_tweet(text=text, in_reply_to_tweet_id=str(reply_to_id))
    return str(resp.data["id"])


def parse_poll_votes(response: Any, options: list[str]) -> dict[str, int] | None:
    """tweepy Response(includes.polls) → {"bull": n, "bear": n}. 형식이 다르면 None."""
    includes = getattr(response, "includes", None) or {}
    polls = includes.get("polls") if isinstance(includes, dict) else None
    if not polls:
        return None
    poll = polls[0]
    raw = poll.get("options") if isinstance(poll, dict) else getattr(poll, "options", None)
    if not raw:
        return None
    by_label = {o.get("label"): int(o.get("votes", 0)) for o in raw}
    if len(options) < 2 or options[0] not in by_label or options[1] not in by_label:
        return None
    return {"bull": by_label[options[0]], "bear": by_label[options[1]]}


def fetch_poll_votes(post_id: str, options: list[str]) -> dict[str, int] | None:
    """투표 득표 조회(읽기 1회). 실패하면 None — 결과 답글에서 적중률 줄만 빠진다."""
    try:
        resp = _client().get_tweet(str(post_id), expansions=["attachments.poll_ids"],
                                   poll_fields=["options", "voting_status"], user_auth=True)
        return parse_poll_votes(resp, options)
    except Exception as e:
        logger.warning(f"[XEngage] 투표 득표 조회 실패: {e}")
        return None
