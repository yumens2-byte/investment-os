# X Engage — 승인 후 게시 (예측 투표 + 결과 답글) v0.1.0

작성 2026-12-22 KST · 상태: PR 초안(미병합) · 기본값: 꺼짐

## 1. 목적

X 계정 참여(투표·답글)를 늘리는 매일 루틴. 마스터가 텔레그램에서 [승인]을 누른 건만 X API로 1회 게시한다.
X는 API 게시물을 자동 게시로 보고 Original Content Rewards 에서 뺄 수 있다(마스터 수용, 2026-12-22).

## 2. 흐름

| 단계 | 시각(KST) | 하는 일 |
| --- | --- | --- |
| gen_poll | 월~금 21:07 | 오늘 밤 세션 투표 초안 → 대기열 → 승인 카드 |
| publish | 07:04~23:54, 10분 간격 | 승인·보류 반영 → 만료 처리 → 승인 건 게시 |
| gen_result | 화~토 07:37 | 방금 끝난 세션 결과 답글 초안 → 대기열 → 승인 카드 |

- 투표: 선택지 "황소 🐂 (상승)" / "곰 🐻 (하락)". 개장(09:30 ET) 전에 마감, 승인 마감은 개장 10분 전.
- 결과 답글: 우리 투표 게시물에만 단다. S&P 500 등락률로 판정(|등락| < 0.05% 보합), 나스닥 병기, 연승, 투표 적중률(득표 조회 성공 시).
- 결과는 yfinance 일봉의 마지막 날짜가 대상 세션과 같을 때만 쓴다(휴장·지연이면 생략).

## 3. 모드

| 모드 | DB | 텔레그램 | X 게시 |
| --- | --- | --- | --- |
| dry_run | 없음 | 없음 | 없음 (초안만 로그) |
| shadow | 대기열 기록 | 승인 카드([SHADOW] 표시) | 없음 — 승인 시 shadow_done |
| live | 대기열 기록 | 승인 카드 | 승인 건만 1회 |

`X_ENGAGE_ENABLED=true` 가 아니면 아무것도 하지 않는다. live 는 Variables 로만 켠다(수동 실행은 dry_run·shadow만).

## 4. 안전장치

- 승인 없으면 게시 없음. 승인 1회 = 게시 1건: awaiting→approved→posting→posted 조건부 전이.
- 게시 실패는 재시도하지 않고 failed 로 남긴다(실제로 올라갔을 수 있으므로 사람이 확인).
- 승인 카드는 마스터 전용 내부 채널(TELEGRAM_PAID_CHANNEL_ID)로만 보내고, 그 채널의 사람 관리자 클릭만 인정한다.
- getUpdates offset 확정을 하지 않는다(nuna_weekly 와 같은 규칙). hero_shorts runner2 를 다시 켜면 콜백을 소비할 수 있으니 그때 전용 봇으로 분리한다.
- 게시 시각을 흩뜨리는 무작위 지연 없음. 자동 좋아요·팔로우·인용·타인 글 답글 없음.
- 게시물은 viral_logs 에 등록하고 protected=true 로 표시해 Auto-Pruning 삭제 대상에서 뺀다.
- (2026-12-28) 대기열은 서버 전용 키(`SUPABASE_SERVICE_ROLE_KEY`)로만 읽고 쓴다. 공개 키는 RLS·권한 회수로 막는다.
  `status='approved'` 행이 곧 게시이므로 STD-DB-03(RLS 비활성 + anon 권한)의 예외다.

## 5. 적용 순서 (마스터)

1. `db/x_engage_schema.sql` 을 Supabase SQL Editor 에서 실행.
2. Variables 등록: `X_ENGAGE_ENABLED=true`, `X_ENGAGE_MODE=shadow`.
3. Viral Performance Tracker 워크플로 다시 켜기(VIRAL_AUTO_DELETE=monitor) — 성과 수집.
4. shadow 3일 확인 후 `X_ENGAGE_MODE=live`.

### 5-1. 2026-12-28 운영 보완 적용 순서 (마스터)

1. 이 보완 PR 머지 (워크플로가 `SUPABASE_SERVICE_ROLE_KEY` 를 쓰게 됨. 시크릿이 비면 실행하지 않음).
2. Supabase SQL Editor 에서 `db/x_engage_schema.sql` 다시 실행 → 대기열 잠금(공개 키 권한 회수).
   1과 2 순서가 바뀌어도 게시는 일어나지 않는다(공개 키 실행은 권한 오류로 멈춤).
3. DB 외부 트리거: `db/x_engage_dispatch.sql` 실행 (기본 `dry_run` = 호출 없이 `private.x_engage_dispatch_log` 에 기록만).
4. GitHub fine-grained PAT 발급(저장소 investment-os 한정, Actions: Read and write) → Supabase Vault 에
   이름 `github_x_engage_dispatch_pat` 으로 저장.
5. 하루 기록 확인 후 `update private.x_engage_dispatch_config set value='live', updated_at=now() where key='mode';`

GitHub cron 은 백업으로 남는다. 같은 단계가 두 번 돌아도 gen_* 는 유일키, publish 는 CAS 선점으로 1회만 게시한다.
concurrency 는 단계별 그룹이라 publish 틱이 대기 중인 gen_poll·gen_result 를 취소하지 않는다.

## 6. 미확인

- 투표 득표를 API로 읽을 수 있는지(실패 시 적중률 줄만 빠짐).
- 투표와 이미지 동시 첨부 가능 여부 — v0.1.0 은 글만 게시.

## 7. 트러블슈팅

### `PGRST205: Could not find the table 'public.x_engage_queue' in the schema cache`

- 원인: `db/x_engage_schema.sql` 이 Supabase 운영 DB에 아직 적용되지 않았다. 코드가 테이블명을 잘못 쓴 것이 아니다 — `engines/x_engage/queue_store.py` 의 `TABLE` 과 SQL 이 모두 `x_engage_queue` 이고, 로그의 힌트 `ia_engagement_events` 는 PostgREST 가 근처의 무관한 테이블을 추천한 것이다.
- 2026-12-22 21:07 KST run `51053400024` 가 이 오류로 실패했다. Variables 는 `X_ENGAGE_ENABLED=true`, `X_ENGAGE_MODE=live` 였으나 §5 1단계(SQL)는 실행되지 않았고, shadow 확인(§5 4단계)도 건너뛰었다.
- 조치(마스터): §5 순서대로 ① Supabase(ccomoimhhttaklfadaos) SQL Editor 에서 `db/x_engage_schema.sql` 실행(`NOTIFY pgrst, 'reload schema';` 포함) → ② `X_ENGAGE_MODE` 를 `shadow` 로 두고 승인 카드 확인 → ③ shadow 3일 확인 후 `live`.
- 코드 가드: 실행 시작 시(모드가 dry_run 이 아니면) `queue_store.ensure_table()` 로 테이블을 먼저 확인한다. 없으면 `SchemaNotReady` → `run_x_engage._report_schema_not_ready()` 가 안내를 로그에 남긴다. GitHub Actions(`GITHUB_ACTIONS=true`) 에서는 `::warning title=X Engage 설정 미완료::…` 경고 주석과 `$GITHUB_STEP_SUMMARY` 를 남기고 종료코드 0으로 끝낸다(10분 간격 publish 크론이 같은 오류로 실패·텔레그램 경보를 반복하지 않게). 로컬 CLI 에서는 종료코드 `78`(EX_CONFIG)을 돌려준다. SQL 적용 후에는 별도 작업 없이 다음 크론부터 정상 동작한다.
