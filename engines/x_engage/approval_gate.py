"""텔레그램 승인 게이트 — gen/hero_shorts/approval.py 패턴을 따른 X Engage 전용판.

fail-closed
  • 봇 토큰·채팅 ID가 없으면 즉시 실패한다(조용한 통과 없음).
  • 콜백은 허용 채팅에서 온 'xe:approve:<id>' / 'xe:hold:<id>' 만 유효하다.
  • 승인 결과 반영은 원장 조건부 전이(awaiting→approved)로 1회만 일어난다.

  • 버튼을 누른 사람이 승인 채널의 실제 관리자(봇 제외)일 때만 유효하다(nuna_weekly S-04 와 같은 규칙).
    관리자 조회에 실패하면 그 회차의 콜백을 모두 무시한다.

getUpdates 공유 주의
  텔레그램 getUpdates 는 봇 토큰 단위 큐다. 같은 봇의 다른 폴러(nuna_weekly 보류 버튼 등)와 서로의
  콜백을 소비하지 않도록, 이 모듈은 nuna_weekly 와 같이 offset 확정(ack)을 하지 않는다. 같은 콜백이
  다시 보여도 원장 전이가 멱등이라 두 번 반영되지 않으며, 텔레그램은 미확정 업데이트를 24시간 뒤 버린다.
  hero_shorts 승인 게이트(zernio_publish_runner2)는 ack 를 하므로, 그 워크플로를 다시 켜면 콜백이
  사라질 수 있다 — 그때는 전용 봇으로 분리한다.

토큰은 URL(/bot<token>/)에 들어가므로 예외 문구는 _redact 를 거친다.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from typing import Any

from engines.x_engage.config import CALLBACK_PREFIX

logger = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot"


class ApprovalError(RuntimeError):
    pass


def _config() -> tuple[str, str]:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("TELEGRAM_PAID_CHANNEL_ID") or "").strip()
    if not token or not chat or "," in chat:
        raise ApprovalError("텔레그램 승인 설정 누락·형식 오류 — fail-closed: 승인 절차 중단")
    return token, chat


def _redact(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


def _call(token: str, method: str, params: dict[str, Any], timeout: int = 30) -> Any:
    req = urllib.request.Request(
        f"{API_BASE}{token}/{method}",
        data=json.dumps(params).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        raise ApprovalError(_redact(f"텔레그램 {method} 호출 실패: {type(e).__name__}: {e}", token)[:300]) from None
    if not payload.get("ok"):
        raise ApprovalError(_redact(f"텔레그램 {method} 실패: {payload.get('description')}", token)[:300])
    return payload.get("result")


def _admin_ids(token: str, chat: str) -> set[int]:
    """승인 채널의 사람 관리자 id. 조회 실패는 예외(fail-closed)."""
    admins = _call(token, "getChatAdministrators", {"chat_id": chat}) or []
    out = set()
    for a in admins:
        user = (a or {}).get("user") or {}
        if type(user.get("id")) is int and user.get("is_bot") is not True:
            out.add(user["id"])
    if not out:
        raise ApprovalError("승인 채널 관리자 조회 결과 없음 — fail-closed")
    return out


def is_valid_presser(cq: dict[str, Any], chat: str, admins: set[int]) -> bool:
    """허용 채널에서, 봇이 아닌 관리자가 누른 콜백인지."""
    frm = cq.get("from") or {}
    msg_chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
    return (type(frm.get("id")) is int and frm["id"] in admins and frm.get("is_bot") is not True
            and str(msg_chat) == str(chat))


def callback_data(decision: str, item_id: int) -> str:
    return f"{CALLBACK_PREFIX}:{decision}:{item_id}"


def parse_callback(data: str) -> tuple[str, int] | None:
    """'xe:approve:12' → ('APPROVED', 12). 형식이 다르면 None."""
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX or parts[1] not in ("approve", "hold"):
        return None
    try:
        item_id = int(parts[2])
    except ValueError:
        return None
    return ("APPROVED" if parts[1] == "approve" else "HOLD"), item_id


def build_request_text(item: dict[str, Any], mode: str, expires_kst: str) -> str:
    kind = "예측 투표" if item["item_type"] == "poll" else "결과 답글"
    head = f"🗳 X 게시 승인 요청 — {kind} ({item['session_date']})"
    if mode == "shadow":
        head = "[SHADOW · 승인해도 X에 게시하지 않음]\n" + head
    body = [head, "", item["body"]]
    opts = item.get("poll_options") or []
    if opts:
        body += ["", "투표 선택지: " + " / ".join(opts)]
    if item.get("reply_to_post_id"):
        body += ["", f"답글 대상 게시물 ID: {item['reply_to_post_id']}"]
    body += ["", f"승인 마감: {expires_kst} KST"]
    return "\n".join(body)


def request_approval(item: dict[str, Any], mode: str, expires_kst: str) -> str:
    """승인 카드 전송. 텔레그램 message_id 반환."""
    token, chat = _config()
    kb = {"inline_keyboard": [[
        {"text": "✅ 승인", "callback_data": callback_data("approve", item["id"])},
        {"text": "⏸ 보류", "callback_data": callback_data("hold", item["id"])},
    ]]}
    sent = _call(token, "sendMessage", {
        "chat_id": chat,
        "text": build_request_text(item, mode, expires_kst)[:4000],
        "reply_markup": kb,
        "disable_web_page_preview": True,
    })
    return str(sent.get("message_id"))


def poll_decisions() -> list[dict[str, Any]]:
    """허용 채널·관리자의 유효 콜백만 돌려준다. ack(offset 확정)는 하지 않는다."""
    token, chat = _config()
    updates = _call(token, "getUpdates", {"timeout": 0, "allowed_updates": ["callback_query"]}) or []
    ours = [u for u in updates if parse_callback(((u or {}).get("callback_query") or {}).get("data", ""))]
    if not ours:
        return []
    admins = _admin_ids(token, chat)
    out = []
    for u in ours:
        cq = u.get("callback_query") or {}
        parsed = parse_callback(cq.get("data", ""))
        if not is_valid_presser(cq, chat, admins):
            logger.warning(f"[XEngage] 권한 없는 콜백 무시: user_id={(cq.get('from') or {}).get('id')}")
            continue
        decision, item_id = parsed
        out.append({
            "item_id": item_id,
            "decision": decision,
            "callback_id": cq.get("id"),
            "message_id": (cq.get("message") or {}).get("message_id"),
            "decided_by": str((cq.get("from") or {}).get("id")),
        })
    return out


def acknowledge(decision: dict[str, Any], note: str) -> None:
    """버튼 응답 + 카드 문구 갱신(실패는 무시 — 원장이 정본)."""
    try:
        token, chat = _config()
        if decision.get("callback_id"):
            _call(token, "answerCallbackQuery",
                  {"callback_query_id": decision["callback_id"], "text": note[:180]})
        if decision.get("message_id"):
            _call(token, "editMessageReplyMarkup",
                  {"chat_id": chat, "message_id": decision["message_id"],
                   "reply_markup": {"inline_keyboard": [[{"text": note[:60], "callback_data": "xe:noop:0"}]]}})
    except Exception as e:
        logger.warning(f"[XEngage] 승인 카드 갱신 실패(무시): {e}")
