# daily_market_raw — Daily_Market_Raw 지표 5종 날짜 괴리 수정 모듈

`Daily_Market_Raw` 문서(`1hoSTVCI518GZXnW-8zAXfID8wSpv2SbNcV_H37QJJlA`)의 지표 5줄
(10년물·VIX·나스닥·WTI·하이일드 스프레드)이 **직전 미국 세션 대신 그 전 세션 값**을
적던 문제를 고치는 모듈입니다. v1.0.0 / 2026-12-22.

## 왜 밀렸나 (실측 증적, 2026-12-22 11:44 KST 기준)

`Daily_Market_Raw` 는 **EDT_UNIVERS Apps Script**(`1756ka4l…`)가 매일 **06:56 KST**
(06:56:40 KST — Drive 개정 이력 최근 60건 중 58건이 06:56, 나머지 2건은 수동 수정
12-13 16:02·12-14 21:21)에 쓰는 문서입니다.
GitHub Actions·저장소 코드 중 이 문서를 쓰거나 읽는 코드는 없습니다(6개 저장소 grep 결과 0건).
지표 5줄은 모두 **FRED `fredgraph.csv` 의 마지막 관측치(observation_date)**를 그대로 옮긴
값이었습니다 — 12-22 06:56 수집분 기준으로 5종 모두 FRED 최신 관측치와 소수점까지 일치합니다.

| 지표 | 문서 값(12-22 06:56) | 괄호 기준일 | FRED 시리즈 | FRED 최신 관측치 | FRED 마지막 업데이트 |
|---|---|---|---|---|---|
| 10년물 국채금리 | 4.98 | 2026-12-18 | DGS10 | 4.98 (12-18) | 12-21 15:17 CST |
| VIX | 17.39 | 2026-12-18 | VIXCLS | 17.39 (12-18) | 12-21 08:37 CST |
| 나스닥 | 24888.18 | 2026-12-18 | NASDAQCOM | 24888.180 (12-18) | 12-18 22:40 CST |
| WTI | 77.73 | 2026-12-15 | DCOILWTICO | 77.73 (12-15) | 12-16 14:35 CST (다음 공표 12-23) |
| 하이일드 스프레드 | 3.65 | 2026-12-18 | BAMLH0A0HYM2 | 3.65 (12-18) | 12-21 09:10 CST |

수집 시각별 기준일 추이(문서 본문에서 확인):

| 수집 시각(KST) | TNX | VIX | 나스닥 | WTI | HY | 그 시각 직전 미국 세션 | 밀린 세션 |
|---|---|---|---|---|---|---|---|
| 12-14 06:56 | 12-10 | 12-10 | 12-11 | 12-08 | 12-10 | 12-11 (금) | TNX·VIX·HY 1, WTI 3 |
| 12-19 06:56 | 12-17 | 12-17 | 12-17 | 12-15 | 12-17 | 12-18 (금) | 1 / 3 |
| 12-20 06:56 | 12-17 | 12-17 | 12-18 | 12-15 | 12-17 | 12-18 (금) | TNX·VIX·HY 1, WTI 3 |
| 12-21 06:56 | 12-18 | 12-18 | 12-18 | 12-15 | 12-18 | 12-18 (금) | WTI 3 |
| 12-22 06:56 | 12-18 | 12-18 | 12-18 | 12-15 | 12-18 | 12-21 (월) | 1 / 4 |

**원인 — 날짜 계산 버그가 아니라 데이터 소스의 공표 지연입니다.**
- FRED의 일별 시리즈(DGS10·VIXCLS·NASDAQCOM·BAMLH0A0HYM2)는 장 마감(16:00 ET) 뒤
  **다음 영업일**에야 갱신됩니다. 06:56 KST = 16:56 ET(마감 56분 뒤)에는 그날 세션 값이
  FRED에 아직 없습니다.
- DCOILWTICO(EIA Spot Prices)는 **주간 공표**입니다. 12-16 14:35 CST 업데이트 후
  다음 공표가 12-23 이라 12-15 값에 머무릅니다.
- 따라서 수집 시각을 옮겨도, FRED를 인용하는 한 해결되지 않습니다.

## 무엇을 하는가

`daily_market_raw.gs` (v1.0.0) — 지표 5줄 생성 모듈.

| 단계 | 내용 |
|---|---|
| 1 | 시세 4종(^TNX, ^VIX, ^IXIC, CL=F)을 **Yahoo Finance chart API v8** 일봉(1mo, 1d)에서 읽는다. 저장소의 `황소 vs 곰` 파이프라인과 같은 소스·검증 규칙 |
| 2 | "확정 봉"만 고른다 — ① 종가 null/0 이하 봉 제외 ② 오늘(ET) 봉인데 16:00 ET 전이면 장중 봉 제외 ③ 지금부터 6시간 이내에 찍힌 봉(선물 야간 세션 라이브 봉) 제외 |
| 3 | FRED(`fredgraph.csv`, 최근 45일 `cosd`/`coed`)는 ① Yahoo 실패 시 폴백 ② 날짜가 더 최신이면 채택 ③ HY 스프레드(`BAMLH0A0HYM2`, Yahoo 대체 없음) 단일 소스 |
| 4 | 괄호 날짜는 **항상 값의 실제 미국 거래일(ET)**. 오늘 날짜로 거짓 라벨을 붙이지 않는다 |
| 5 | Yahoo 심볼 간 1.2초 간격, 5xx/429/네트워크 3회 재시도, 4xx 즉시 중단 |
| 6 | 전부 실패하면 `ScriptProperties` `DMR_LAST_GOOD` 직전 성공분으로 대체하고 줄 끝에 `(직전 수집분)` 표기. 캐시도 없으면 `: 수집 실패 (<사유>)` |
| 7 | 어떤 경우에도 throw 하지 않는다 |

수정 후 같은 시각(12-22 07:30 KST 기준, 같은 날 22:50Z 픽스처) 예상 본문:

```
[Daily Market Raw - 2026-12-22 07:30 KST 수집 / 괄호 안은 값의 미국 기준일]

- 10년물 국채금리(TNX) (2026-12-21) : 5.01
- VIX 지수 (2026-12-21) : 17.00
- 나스닥 종가 (2026-12-21) : 25017.28
- WTI 유가 (2026-12-18) : 81.25
- 하이일드 스프레드 (2026-12-18) : 3.65
```

(기존과 줄 형식 `- 라벨 (YYYY-MM-DD) : 값` 은 그대로입니다.)

> WTI 줄은 픽스처 캡처 시각(12-22 02:49Z)에 CL=F 의 12-21 봉 `close` 가 null 이라
> 12-18 봉(81.25)이 선택된 것입니다. 같은 날 07:37 KST 에 실행된 `황소 vs 곰` 파이프라인은
> CL=F 12-21 종가 81.81 을 받았으므로, 실행 시각에 따라 WTI 도 12-21 로 잡힐 수 있습니다.

## 설치 (EDT_UNIVERS Apps Script — 사람이 붙여넣기)

> 이 저장소에는 앱스 스크립트 프로젝트 소스가 없습니다(Drive `download` → `400 conversion is not supported`).
> 프로젝트: Drive `Investment_OS` 폴더의 `EDT_UNIVERS`(`1756ka4lRhaVVes2B-FVfULg4bQ4Ut4hqLIz1PX36lonQGJhOWrxVgYjS`).

1. `daily_market_raw.gs` 파일 내용을 EDT_UNIVERS 프로젝트에 `daily_market_raw.gs` 로 추가한다
   (같은 프로젝트에 이미 붙인 `headline_feed.gs` 와 이름 충돌 없음 — 모든 함수가 `dmr_` 접두사).
2. 기존에 지표 5줄을 직접 조립하던 부분(헤더 `[Daily Market Raw - …]` + `- 10년물 …` 5줄)을 아래로 교체한다.

```javascript
var dmr = buildDailyMarketRawLines_();
var bodyLines = [dmr.header, ''].concat(dmr.lines);
// 기존처럼 본문 앞부분에 write 하고, 이어서 빈 줄 + "[Market Context (Headlines)]" + 헤드라인 줄
```

3. (권장) 시간 기반 트리거를 **06:56 KST → 07:30 KST** 로 옮긴다.
   06:56 KST = 16:56 ET 는 미국장 마감 56분 뒤라 Yahoo 일봉 확정이 아직 아닐 수 있습니다.
   `황소 vs 곰` 파이프라인이 07:20~07:37 KST 실행에서 7종목 당일 세션 확정 봉을 확인한
   실측 창(16:43 ET `regularMarketTime`)과 같은 시각대입니다. 07:30 KST 그대로 두고
   06:56 트리거를 하나 더 두어도 됩니다(같은 결과면 문서만 다시 씀).
4. 옵션: WTI를 기존처럼 FRED EIA **현물**(DCOILWTICO) 기준으로 두고 싶으면
   `DMR_METRICS` 의 WTI 줄에서 `yahoo: 'CL=F'` → `yahoo: null` 로 바꾼다
   (그 대신 WTI는 다시 주간 공표 지연을 탄다). 기본값은 `CL=F` 선물 일봉이며
   12-18 종가 81.25 는 EIA 현물(12-15, 77.73)과 기준이 다릅니다.

## 검증

```bash
node --test apps_script/
```

- 2026-12-22 로컬 실행: **34 pass / 0 fail** (`headline_feed` 18 + `daily_market_raw` 16)
- 픽스처는 2026-12-22 02:49Z 실제 응답입니다.
  - `fixtures/yahoo_chart_{TNX,VIX,IXIC,CL}_2026-12-22.json` — query1.finance.yahoo.com v8 chart (1mo, 1d)
  - `fixtures/fred_{DGS10,VIXCLS,NASDAQCOM,DCOILWTICO,BAMLH0A0HYM2}_2026-12-22.csv` — fredgraph.csv
- 테스트가 고정하는 것:
  - 장 마감 후(월 17:30 ET) → 12-21 확정 봉 / 장중(월 14:00 ET) → 12-18 봉 / 토요일 → 12-18 봉
  - CL=F 의 종가 null 봉(12-21)과 6시간 이내 라이브 봉(12-22 02:39Z) 건너뛰기
  - Yahoo 전부 실패 → FRED 폴백이 **현재 Daily_Market_Raw 본문 값(12-18 기준)을 그대로 재현**
  - 전부 실패 + 캐시 없음 → `수집 실패 (<사유>)` 줄, throw 없음

### CI 연결 (마스터 작업 1건)

이 PR 은 워크플로 파일을 포함하지 못했습니다(GitHub App 토큰에 `workflows` 권한 없음).
`.github/workflows/apps-script-tests.yml` 한 파일을 추가하면 이후부터 `node --test apps_script/` 가
PR 마다 돕니다.

```yaml
name: Apps Script Tests

"on":
  pull_request:
    paths:
      - "apps_script/**"
      - ".github/workflows/apps-script-tests.yml"
  push:
    branches: [main]
    paths:
      - "apps_script/**"
      - ".github/workflows/apps-script-tests.yml"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  apps-script-tests:
    name: apps_script 회귀 테스트 (node --test)
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "20"
      - run: node --test apps_script/
```

## 이 모듈이 하지 않는 것 / 남는 한계

- **하이일드 스프레드(BAMLH0A0HYM2)** 는 FRED 단일 소스라 1세션 지연이 남습니다
  (12-22 06:56 기준 12-18). 괄호 날짜로 실제 기준일이 그대로 드러납니다. Yahoo 대체 지표가
  없고 ETF 프록시(HYG/IEF)는 지표 정의가 달라지므로 이번 수정에 넣지 않았습니다.
- 미국 휴장일 달력은 넣지 않았습니다. 마지막 확정 일봉의 **실제 거래일**을 그대로 쓰므로
  휴장일 다음 날에도 거짓 날짜가 붙지 않습니다.
- Docs 본문을 Doc API로 쓰지는 않습니다. 설치·트리거 변경은 사람이 EDT_UNIVERS에서 합니다.
- 차단·우회는 하지 않습니다. Yahoo가 막히면 FRED 폴백(기존 동작)으로 떨어지고 사유가 남습니다.
