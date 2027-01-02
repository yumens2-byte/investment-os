"""feebiz 실행 진입점 (DN2027_0156).

    python -m feebiz facts|guard|weekly|publish|metrics [--week-start YYYY-MM-DD] [--task collect|nuna_baseline]

모드는 RUN_MODE 환경변수로만 받는다(runmode.py). 종료코드 0 정상 · 1 확인 필요 · 2 실행 조건 위반.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback

from gen.nuna_weekly import secret_env

from . import ledger, notify, pipeline, runmode, topics

VERSION = "1.1.0"
log = logging.getLogger("feebiz.main")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="feebiz")
    ap.add_argument("step", choices=["facts", "guard", "weekly", "publish", "metrics"])
    ap.add_argument("--week-start", default="")
    ap.add_argument("--task", choices=["collect", "nuna_baseline"], default="collect")
    a = ap.parse_args(argv)
    secret_env.setup_logging()
    log.info("[feebiz:main] v%s 시작 · %s", VERSION, a.step)
    ctx = pipeline.Context(mode=runmode.from_env(), scheduled_run=runmode.is_schedule(),
                           run_info={"run_id": os.environ.get("GITHUB_RUN_ID", "")})
    try:
        week = topics.parse_week_start(a.week_start) if a.week_start else None
        if a.step == "facts":
            return pipeline.run_facts(ctx, week)
        if a.step == "weekly":
            return pipeline.run_weekly(ctx, week)
        if a.step == "publish":
            if week is None:
                raise topics.TopicError("publish 는 --week-start 가 필요합니다")
            return pipeline.run_publish(ctx, week)
        return pipeline.run_guard(ctx) if a.step == "guard" else pipeline.run_metrics(ctx, a.task)
    except (runmode.ModeError, topics.TopicError) as e:
        notify.annotate("error", str(e))
        return 2
    except ledger.TableMissing as e:
        notify.annotate("warning" if ctx.scheduled_run else "error", str(e))
        return 0 if ctx.scheduled_run else 1
    except Exception as e:
        # 추적 정보에도 비밀값이 섞일 수 있어 마스킹한 뒤에만 출력한다
        log.error("%s", secret_env.redact(traceback.format_exc(), 4000))
        notify.annotate("error", f"{a.step} 중단: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
