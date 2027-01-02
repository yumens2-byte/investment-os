"""feebiz/notify.py — Notion 미리보기와 GitHub 실행 요약 (DN2027_0156).

부모 페이지와 호출 방식은 engines/viral_daily_report.py 를 따른다(같은 상수를 불러 쓴다).
텔레그램은 직접 쓰지 않는다. 실패 알림은 실행 실패 → 기존 Watchdog 이 맡는다.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from engines.viral_daily_report import NOTION_OPS_PAGE_ID
from gen.nuna_weekly import secret_env

from . import channels, config, topics, validate

VERSION = "1.1.0"
log = logging.getLogger("feebiz.notify")

API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
MAX_BLOCKS = 100
LABEL = {"fx_flip": "환율 반전", "lev_gap": "3배 레버리지", "ant_talk": "손실 공감"}
NAMES = {"youtube": "YouTube 쇼츠", "instagram": "Instagram 릴스", "facebook": "Facebook 릴스", "threads": "Threads"}


class NotifyError(RuntimeError):
    """미리보기 작성 실패(메시지는 마스킹됨)."""


def preview(items: Sequence[Mapping[str, Any]], week: date) -> list[tuple[str, str]]:
    """(종류, 글) 목록. items = {episode_id, facts, copy, media, scheduled_for, krw}"""
    out = [("p", f"승인 방법: GitHub Actions 의 feebiz-publish 를 week_start={week.isoformat()}, mode=live 로 실행합니다. "
                 "실행하지 않으면 발행되지 않습니다.")]
    for it in items:
        f, when = it["facts"], datetime.fromisoformat(it["scheduled_for"]).astimezone(config.KST)
        out.append(("h2", f"{LABEL[f['topic']]} · {when:%m-%d %H:%M} KST 예약 예정"))
        out.append(("li", f"회차 {it['episode_id']} · 음성 비용 {it['krw']:.1f}원"))
        values = topics.display_values(f)
        if values:
            out.append(("li", "수치 " + ", ".join(f"{k} {v}" for k, v in values.items() if k != "BASIS")))
            out.append(("li", f"기준 {values['BASIS']} · 시작일 {f['base_date']} · 출처 {f['source']}"))
        out += [("li", f"⚠️ 확인 필요: {w}") for w in validate.warnings(f, it["copy"])]
        m = it["media"]
        out += [("li", f"영상 {m['video']['main']}"), ("li", f"Instagram 표지 {m['cover']['main']}"),
                ("li", f"Threads 카드 {m['card']['main']}")]
        for p, t in channels.texts(f, it["copy"], when.date()).items():
            out.append(("h3", NAMES[p] + (f" · 주제 태그 {t['topic_tag']}" if t.get("topic_tag") else "")))
            out.append(("p", (f"[제목] {t['title']}\n" if t["title"] else "") + t["body"]
                        + (f"\n[첫 답글] {t['first_comment']}" if t.get("first_comment") else "")))
    return out


def _block(kind: str, text: str) -> dict[str, Any]:
    name = {"h2": "heading_2", "h3": "heading_3", "li": "bulleted_list_item", "p": "paragraph"}[kind]
    return {"object": "block", "type": name, name: {"rich_text": [{"type": "text", "text": {"content": text[:1900]}}]}}


def to_notion(rows: Sequence[tuple[str, str]], week: date, session: Any = None) -> str:
    """운영 현황 페이지 아래에 1쪽을 만들고 page id 를 돌려준다."""
    log.info("[feebiz:notify] v%s 시작", VERSION)
    headers = {"Authorization": f"Bearer {secret_env.require('NOTION_API_KEY')}", "Notion-Version": NOTION_VERSION,
               "Content-Type": "application/json"}
    if session is None:
        import requests

        session = requests.Session()
    if len(rows) > MAX_BLOCKS:
        raise NotifyError(f"미리보기 블록이 {MAX_BLOCKS}개를 넘음: {len(rows)}")
    body = {"parent": {"page_id": NOTION_OPS_PAGE_ID},
            "properties": {"title": {"title": [{"text": {"content": f"feebiz 미리보기 — {week.isoformat()} 주"}}]}},
            "children": [_block(k, t) for k, t in rows]}
    try:
        r = session.post(f"{API}/pages", headers=headers, json=body, timeout=30)
    except Exception as e:
        raise NotifyError(f"Notion 연결 실패: {type(e).__name__}") from None
    if r.status_code != 200:
        raise NotifyError(f"Notion HTTP {r.status_code}: {secret_env.redact(r.text, 200)}")
    return str(r.json()["id"])


def to_summary(rows: Sequence[tuple[str, str]], title: str) -> bool:
    """GitHub 실행 요약에 쓴다. 로컬 실행처럼 요약 파일이 없으면 False."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False
    mark = {"h2": "## ", "h3": "### ", "li": "- ", "p": ""}
    text = f"# {title}\n\n" + "\n\n".join(mark[k] + t for k, t in rows) + "\n"
    with Path(path).open("a", encoding="utf-8") as f:
        f.write(secret_env.redact(text))
    return True


def annotate(level: str, text: str) -> None:
    """GitHub 화면 주석(error|warning). 줄바꿈은 한 줄로 접는다."""
    print(f"::{level}::{secret_env.redact(text, 400)}".replace("\n", " "), flush=True)
