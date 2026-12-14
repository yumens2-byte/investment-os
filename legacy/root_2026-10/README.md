# legacy/root_2026-10 — 루트 사본 보관소

2026-12-14, R-003(루트 중복 사본) 정리의 1단계. **삭제가 아니라 이동**이다(이력·내용 보존).

## 왜 여기 있나

저장소 루트에 있던 `.py` 14개는 패키지(`engines/`, `publishers/`, `core/`, `collectors/`, `gen/hero_shorts/`)의 정본과 같은 이름을 가진 **갈라진 옛 사본**이다. 마지막 손질은 모두 2026-10-21 일괄 커밋 `1d146ed "코드 품질 강화"`이고, 이후 정본만 갱신됐다. 바이트 동일 사본은 0건이며, 여러 파일은 머리말과 내용이 서로 뒤섞여 있다(예: 루트 `dashboard_builder.py`의 머리말은 `publishers/x_publisher.py`, 루트 `reddit_client.py`의 머리말은 `scheduler.py`).

## 옮긴 파일과 정본

| 옮긴 파일 | 정본 |
|---|---|
| `alert_engine.py` | `engines/alert_engine.py` |
| `regime_engine.py` | `engines/regime_engine.py` |
| `risk_engine.py` | `engines/risk_engine.py` |
| `gemini_gateway.py` | `core/gemini_gateway.py` |
| `dashboard_builder.py` | `publishers/dashboard_builder.py` |
| `image_generator.py` | `publishers/image_generator.py` |
| `telegram_publisher.py` | `publishers/telegram_publisher.py` |
| `x_publisher.py` | `publishers/x_publisher.py` |
| `reddit_client.py` | `collectors/reddit_client.py` |
| `pipeline.py` | `gen/hero_shorts/pipeline.py` |
| `assemble_qc.py` | `gen/hero_shorts/assemble_qc.py` |
| `ledger.py` | `gen/hero_shorts/ledger.py` |
| `publish_runtime.py` | `gen/hero_shorts/publish_runtime.py` |
| `test_all.py` | `gen/hero_shorts/tests/test_all.py` |

## 이동 근거 (실측)

- 저장소 전체 AST 스캔 결과 위 14개 이름을 import 하는 곳은 0건. `importlib`·`__import__`·`runpy` 같은 동적 import 0건.
  - `assemble_qc`·`ledger`·`publish_runtime`은 루트 `pipeline.py`의 `from . import ...`에서만 참조되는데, 그 루트 `pipeline.py` 자체가 참조 0건이므로 함께 옮겼다.
- 워크플로 31개가 실행하는 파이썬 진입점은 `main.py`, `edt/edt_snapshot.py`, `gen/hero_shorts/monitor/*`, `tools/std_check.py`, `tests/*` 뿐이다.
- **루트 `run_weekend.py`는 옮기지 않았다** — `main.py:356`이 `import run_weekend`로 실제 사용하며, `weekend_content.yml`이 `python main.py weekend`를 실행한다. 같은 이유로 `run_market.py`·`run_view.py`·`run_alert.py`·`scheduler.py`·`pilot_test.py`도 루트에 남는다(`main.py` 및 `tests/`가 import).

## 검증

이동 후: `python main.py --help` exit 0 · `python -m compileall -q .` exit 0 · `python tools/std_check.py` 신규 오류 0(기존 21건 그대로) · `run_market`·`run_view`·`run_alert`·`run_weekend`·`scheduler`·`pilot_test` import 성공.

## 되돌리기

```bash
git mv legacy/root_2026-10/<file>.py ./<file>.py
```
