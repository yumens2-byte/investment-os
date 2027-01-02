"""워크플로·SQL 계약."""
import re

import pytest
import yaml

from feebiz import config

ROOT = config.PKG_DIR.parent
WF = {n: (ROOT / ".github/workflows" / f"feebiz_{n}.yml").read_text(encoding="utf-8")
      for n in ("facts", "weekly", "publish", "metrics")}
SECRETS = {"SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GEMINI_API_SUB_PAY_KEY", "NOTION_API_KEY",
           *config.ZERNIO_KEY_ENV.values(), *config.ACCOUNT_ENV.values()}


def test_only_existing_ten_secrets():
    used = {s for t in WF.values() for s in re.findall(r"secrets\.(\w+)", t)}
    assert used == SECRETS and len(SECRETS) == 10
    for t in WF.values():
        assert "vars." not in t and "DRY_RUN" not in t and "ANTHROPIC" not in t and "TELEGRAM" not in t


@pytest.mark.parametrize("name", WF)
def test_no_expression_inside_run(name):
    for job in yaml.safe_load(WF[name])["jobs"].values():
        assert all("${{" not in s.get("run", "") for s in job["steps"])


def test_modes_and_triggers():
    on = {n: yaml.safe_load(t)[True if True in yaml.safe_load(t) else "on"] for n, t in WF.items()}
    assert set(on["publish"]) == {"workflow_dispatch"}
    for n in ("facts", "weekly", "metrics"):
        assert on[n]["workflow_dispatch"]["inputs"]["mode"]["options"] == ["dry_run", "shadow"]
        fixed = "dry_run" if n == "metrics" else "shadow"      # 예약 실행 고정 모드. live 는 어디에도 없다
        assert set(re.findall(r"inputs\.mode \|\| '(\w+)' }}", WF[n])) == {fixed}
        assert on[n]["workflow_dispatch"]["inputs"]["mode"]["default"] == "dry_run"
    assert on["publish"]["workflow_dispatch"]["inputs"]["mode"]["default"] == "dry_run"
    assert [s["cron"] for s in on["facts"]["schedule"]] == ["17 21 * * 6", "17 3 * * 2,4"]
    assert "github.actor == github.repository_owner && github.triggering_actor == github.repository_owner" in WF["publish"]
    assert all("cancel-in-progress: false" in t for t in WF.values())


def test_sql_tables_are_locked_down():
    sql = (config.PKG_DIR / "sql" / "feebiz_001_tables.sql").read_text(encoding="utf-8")
    tables = re.findall(r"CREATE TABLE public\.(\w+)", sql)
    assert len(tables) == 5 and set(tables) == set(re.findall(r"ALTER TABLE public\.(\w+)\s+ENABLE ROW LEVEL", sql))
    assert "FROM PUBLIC, anon, authenticated" in sql
    assert re.search(r"GRANT SELECT ON public\.feebiz_copies TO service_role", sql)
    assert "DELETE" not in re.sub(r"--.*", "", sql)


def test_every_module_has_version():
    for p in config.PKG_DIR.glob("*.py"):
        assert re.search(r'^VERSION = "', p.read_text(encoding="utf-8"), re.M), p.name
