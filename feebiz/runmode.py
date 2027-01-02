"""feebiz/runmode.py — 3단계 모드 판정 단일 함수 (DN2027_0156, STD-MODE-02 예외 승인·05·06).

정확히 'shadow'·'live' 문자열만 인정한다. 빈 값·공백 포함·대문자·오타는 모두 dry_run 이다.
공유 스위치(다른 파이프라인의 모드 값)는 읽지 않는다.
"""
from __future__ import annotations

import os

VERSION = "1.1.0"

DRY, SHADOW, LIVE = "dry_run", "shadow", "live"
LIVE_TASKS = frozenset({"publish"})


class ModeError(RuntimeError):
    """허용되지 않은 모드·실행 주체."""


def parse(raw: str | None) -> str:
    return raw if raw in (SHADOW, LIVE) else DRY


def from_env() -> str:
    return parse(os.environ.get("RUN_MODE"))


def require(task: str, mode: str) -> str:
    """publish 이외의 단계는 live 를 거부한다(강등이 아니라 중단)."""
    if mode == LIVE and task not in LIVE_TASKS:
        raise ModeError(f"{task} 단계는 live 로 실행할 수 없습니다 — publish 전용")
    return mode


def require_actions(mode: str) -> None:
    """shadow·live 는 GitHub Actions 에서만 허용한다 — 로컬 PC 의 유료 호출·DB 쓰기·발행을 막는다."""
    if mode != DRY and os.environ.get("GITHUB_ACTIONS") != "true":
        raise ModeError(f"{mode} 는 GitHub Actions 에서만 실행할 수 있습니다")


def is_schedule() -> bool:
    return os.environ.get("GITHUB_EVENT_NAME") == "schedule"


def require_owner_dispatch() -> str:
    """live 발행은 레포 소유자가 직접 누른 workflow_dispatch 에서만 허용한다. 실행 계정 이름을 돌려준다."""
    env = os.environ
    owner = env.get("GITHUB_REPOSITORY_OWNER", "")
    if env.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise ModeError("live 발행은 수동 실행(workflow_dispatch)에서만 허용됩니다")
    if not owner or env.get("GITHUB_ACTOR") != owner or env.get("GITHUB_TRIGGERING_ACTOR") != owner:
        raise ModeError("live 발행은 레포 소유자만 실행할 수 있습니다")
    return owner
