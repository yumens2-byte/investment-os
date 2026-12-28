"""X Engage 운영 보완 (2026-12-28) — 대기열 서버 키 전용화 + DB 외부 트리거.

워크플로·SQL 파일의 계약을 문자열로 확인한다 (DB·GitHub 호출 없음).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "x_engage.yml"
SCHEMA = ROOT / "db" / "x_engage_schema.sql"
DISPATCH = ROOT / "db" / "x_engage_dispatch.sql"


def _wf() -> dict:
    data = yaml.safe_load(WF.read_text(encoding="utf-8"))
    # PyYAML 은 'on' 키를 True 로 읽는다
    if True in data and "on" not in data:
        data["on"] = data.pop(True)
    return data


def _sql_without_comments(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    )


# ── 워크플로 ─────────────────────────────────────────────────────

def test_workflow_uses_service_role_key_for_queue():
    env = _wf()["env"]
    assert env["SUPABASE_KEY"] == "${{ secrets.SUPABASE_SERVICE_ROLE_KEY }}"
    assert "secrets.SUPABASE_KEY }}" not in WF.read_text(encoding="utf-8")


def test_workflow_refuses_to_run_without_db_credentials():
    text = WF.read_text(encoding="utf-8")
    assert '[ -z "$SUPABASE_URL" ] || [ -z "$SUPABASE_KEY" ]' in text
    gate = text.split("Skip when disabled", 1)[1].split("actions/checkout", 1)[0]
    assert "exit 1" in gate


def test_dispatch_has_scheduler_source_input():
    inputs = _wf()["on"]["workflow_dispatch"]["inputs"]
    assert inputs["source"]["options"] == ["manual", "scheduler"]
    assert inputs["source"]["default"] == "manual"
    # 수동 실행은 여전히 live 불가
    assert inputs["mode"]["options"] == ["dry_run", "shadow"]


def test_mode_expression_scheduler_follows_variables():
    expr = _wf()["env"]["X_ENGAGE_MODE"]
    assert "github.event.inputs.source != 'scheduler'" in expr
    assert "vars.X_ENGAGE_MODE || 'shadow'" in expr


def _resolve_mode(event: str, source: str | None, mode_input: str | None, var: str | None) -> str:
    """X_ENGAGE_MODE 식을 GitHub 식 규칙(&&·|| 는 값 반환)대로 흉내 낸다."""
    manual = event == "workflow_dispatch" and source != "scheduler"
    first = mode_input if manual else None
    return first or var or "shadow"


def test_mode_resolution_cases():
    assert _resolve_mode("schedule", None, None, "live") == "live"
    assert _resolve_mode("workflow_dispatch", "scheduler", "dry_run", "live") == "live"
    assert _resolve_mode("workflow_dispatch", "scheduler", "dry_run", None) == "shadow"
    assert _resolve_mode("workflow_dispatch", "manual", "dry_run", "live") == "dry_run"
    assert _resolve_mode("workflow_dispatch", "manual", "shadow", "live") == "shadow"


def test_no_random_delay_added():
    text = WF.read_text(encoding="utf-8")
    assert "RANDOM" not in text and "sleep" not in text


# ── 대기열 권한 ──────────────────────────────────────────────────

def test_schema_locks_queue_to_service_role():
    sql = _sql_without_comments(SCHEMA)
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "DISABLE ROW LEVEL SECURITY" not in sql
    assert "REVOKE ALL ON public.x_engage_queue FROM PUBLIC, anon, authenticated;" in sql
    assert "REVOKE ALL ON SEQUENCE public.x_engage_queue_id_seq FROM PUBLIC, anon, authenticated;" in sql
    for line in sql.splitlines():
        if line.strip().upper().startswith("GRANT"):
            assert "anon" not in line and "authenticated" not in line, line
    assert "GRANT SELECT, INSERT, UPDATE ON public.x_engage_queue TO service_role;" in sql


def test_schema_stays_idempotent():
    sql = _sql_without_comments(SCHEMA)
    assert "CREATE TABLE IF NOT EXISTS public.x_engage_queue" in sql
    assert "CREATE INDEX IF NOT EXISTS" in sql
    assert "DROP " not in sql.upper()


# ── DB 외부 트리거 ──────────────────────────────────────────────

def test_dispatch_defaults_to_dry_run_and_bad_values_fall_back():
    sql = _sql_without_comments(DISPATCH)
    assert "values ('mode', 'dry_run')" in sql
    assert "on conflict (key) do nothing" in sql
    assert "v_mode := 'dry_run';" in sql


def test_dispatch_calls_x_engage_with_scheduler_source():
    sql = _sql_without_comments(DISPATCH)
    assert "/repos/yumens2-byte/investment-os/actions/workflows/x_engage.yml/dispatches" in sql
    assert "'source', 'scheduler'" in sql
    assert "'step', p_step" in sql
    assert "github_x_engage_dispatch_pat" in sql


def test_dispatch_only_known_steps_and_publish_only_when_work_exists():
    sql = _sql_without_comments(DISPATCH)
    assert "p_step not in ('gen_poll', 'gen_result', 'publish')" in sql
    assert "q.status in ('awaiting_approval', 'approved')" in sql
    assert "'skipped_idle'" in sql


def test_dispatch_tables_and_functions_are_private():
    sql = _sql_without_comments(DISPATCH)
    for obj in (
        "private.x_engage_dispatch_config",
        "private.x_engage_dispatch_log",
        "function private.x_engage_dispatch(text, timestamptz)",
        "function private.x_engage_dispatch_reconcile()",
    ):
        assert re.search(rf"revoke all on {re.escape(obj)} from public, anon, authenticated", sql), obj
    assert sql.count("security definer") == 2
    assert sql.count("set search_path to ''") == 2


def test_dispatch_cron_matches_workflow_cron():
    sql = _sql_without_comments(DISPATCH)
    crons = [c["cron"] for c in _wf()["on"]["schedule"]]
    assert "7 12 * * 1-5" in crons and "37 22 * * 1-5" in crons
    assert "'x_engage_dispatch_gen_poll',   '7 12 * * 1-5'" in sql
    assert "'x_engage_dispatch_gen_result', '37 22 * * 1-5'" in sql
    # publish 는 GitHub 과 같은 시간대(UTC 0-14·22-23시)
    assert "'2-59/10 0-14,22,23 * * *'" in sql
    assert "0-14,22,23" in crons[2]


def test_dispatch_has_rollback_block():
    text = DISPATCH.read_text(encoding="utf-8")
    assert "[ROLLBACK]" in text
    for job in ("gen_poll", "gen_result", "publish", "reconcile"):
        assert f"cron.unschedule('x_engage_dispatch_{job}')" in text


def test_concurrency_group_is_per_step():
    group = _wf()["concurrency"]["group"]
    assert "github.event.inputs.step" in group
    assert "'7 12 * * 1-5' && 'gen_poll'" in group
    assert "'37 22 * * 1-5' && 'gen_result'" in group
    assert group.rstrip("}").rstrip().endswith("'publish'")
    assert _wf()["concurrency"]["cancel-in-progress"] is False
