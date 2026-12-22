# headline_feed — Daily_Market_Raw 헤드라인 수집 방어 모듈

`Daily_Market_Raw` 의 `[Market Context (Headlines)]` 를 채우는 헤드라인 수집부를
**HTML 응답에 죽지 않게** 만드는 모듈입니다. v1.0.0 / 2026-12-14.

## 왜 필요한가 (실측 증적)

2026-12-14 06:56 KST 수집분 `Daily_Market_Raw`
(`1hoSTVCI518GZXnW-8zAXfID8wSpv2SbNcV_H37QJJlA`) 의 본문:

```
- 헤드라인 수집 실패: Caught SAXException: org.xml.sax.SAXParseException;
  lineNumber: 52; columnNumber: 5;
  The element type "meta" must be terminated by the matching end-tag "</meta>".
```

- `<meta>` 는 HTML 의 void 요소입니다. XML 로서는 반드시 `</meta>` 로 닫혀야 하므로,
  이 메시지는 **파서에 넘어간 본문이 RSS/XML 이 아니라 HTML 문서였다**는 뜻입니다.
  (차단 페이지·오류 페이지·안내 페이지가 status 200 으로 오는 경우가 대표적입니다.)
- 지표(10Y·VIX·나스닥·WTI·HY)는 정상 수집됐고 **헤드라인만** 실패했습니다.
  즉 수집 파이프라인 전체가 아니라 "XML 파싱 단계 한 곳"의 방어 부재 문제입니다.
- 2026-12-13 16:02 수집분에도 같은 문구가 있었고, 12-14 06:56 분에도 그대로였습니다
  (2일 연속 동일 실패 = 우연이 아니라 구조).

## 무엇을 하는가

| 단계 | 방어 내용 |
|---|---|
| 1 | `muteHttpExceptions` 로 상태코드를 직접 본다. 5xx·네트워크 오류는 재시도, 4xx 는 즉시 중단 |
| 2 | 본문 **스니핑**: `<!doctype html>`, `<html>`, `<head>`, `<meta`(RSS 루트 없음) → `html` 로 판정 |
| 3 | `html`/`json`/`empty` 본문은 **XmlService 에 넘기지 않는다** ← SAXParseException 차단 지점 |
| 4 | XML 이면 `XmlService.parse`, 실패하면 정규식 폴백(`<item>/<entry>` 의 `<title>`) |
| 5 | 피드 하나가 실패해도 나머지 피드 결과를 살린다 (부분 실패 허용) |
| 6 | 전부 실패하면 `ScriptProperties` 의 **직전 성공 수집분**으로 대체하고 사유만 남긴다 |
| 7 | 어떤 경우에도 throw 하지 않는다 (호출부 try/catch 불필요) |

실패 사유 코드(본문에 그대로 남는 값):

```
http_403  http_404  http_500  html_response_403  html_response_200
json_response_502  empty_body  no_items  network_error  no_feed_configured
```

## 설치 (EDT_UNIVERS Apps Script)

> 이 저장소에는 앱스 스크립트 프로젝트 소스가 없습니다. 아래는 **붙여넣기 설치** 절차입니다.
> 프로젝트: Drive `Investment_OS` 폴더의 `EDT_UNIVERS`
> (`1756ka4lRhaVVes2B-FVfULg4bQ4Ut4hqLIz1PX36lonQGJhOWrxVgYjS`)

1. `headline_feed.gs` 파일 내용을 EDT_UNIVERS 프로젝트에 `headline_feed.gs` 로 추가한다.
2. 기존 헤드라인 수집 함수에서 **URL 목록만** 남기고 나머지를 아래로 교체한다.

```javascript
// 기존: try { var xml = XmlService.parse(text); ... } catch (e) { "헤드라인 수집 실패: " + e }

var HLF_FEED_URLS = [
  'https://news.google.com/rss/search?q=%EA%B8%88%EB%A6%AC&hl=ko&gl=KR&ceid=KR:ko',
  'https://news.google.com/rss/search?q=US+stock+market&hl=en-US&gl=US&ceid=US:en'
];

function buildMarketContextLines() {
  var result = collectHeadlines_(HLF_FEED_URLS, hlfCacheFromProperties_(), {
    limitPerFeed: 5,
    limitTotal: 8
  });
  return renderMarketContextLines_(result);
}
```

3. `[Market Context (Headlines)]` 아래에 `buildMarketContextLines()` 반환 줄을 그대로 쓴다.
4. (권장) 실패 사유를 로그로 남긴다: `console.log(JSON.stringify(result.results))`.

성공 시 본문 예:

```
[Market Context (Headlines)]
- <헤드라인 1>
- <헤드라인 2>
```

전부 실패했지만 직전 성공분이 있을 때:

```
[Market Context (Headlines)]
- (오늘 수집 실패: html_response_403@1 — 직전 성공 수집분으로 대체)
- <직전 헤드라인 1>
```

이번처럼 처음부터 전부 실패해 캐시도 없을 때:

```
[Market Context (Headlines)]
- 헤드라인 수집 실패: html_response_403@1
```

## 피드 선택 주의

- 한국 언론사 RSS 직링크(한경·매경 등)는 데이터센터 IP 에서 **403 + Cloudflare 차단 HTML**
  을 돌려주는 것을 2026-12-14 에 확인했습니다. IP 가 바뀌면 다시 될 수도, 안 될 수도 있는
  구조라 근본 해결이 아닙니다. **Google News RSS(`news.google.com/rss/...`)는 같은 시점
  정상 XML(200)을 반환**했으므로, 차단되는 직링크는 Google News 검색 피드로 대체하는 편이
  안정적입니다.
- 피드는 2개 이상 두세요. 한 곳이 막혀도 나머지로 본문이 채워집니다(테스트
  `collectHeadlines_: 피드 하나가 HTML 로 막혀도 …` 가 이 동작을 고정합니다).

## 테스트

```bash
node --test apps_script/
```

- 18개 케이스 / 픽스처 2개(`fixtures/`): 실제 Google News RSS 응답, 실제 403 차단 HTML 응답
- 2026-12-14 로컬 실행 결과: `# pass 18 / # fail 0`

### CI 연결 (마스터 작업 1건)

이 PR 은 워크플로 파일을 포함하지 못했습니다. GitHub App 토큰에 `workflows` 권한이 없어
`refusing to allow a GitHub App to create or update workflow ... without workflows permission`
으로 push 가 거절됩니다. 아래 파일을 직접 추가하거나 GitHub App 설치에서 **Workflows** 권한을
켜면 이후부터 이 저장소에서 테스트가 CI 로 돌아갑니다.

`.github/workflows/apps-script-headline-feed.yml`:

```yaml
name: Apps Script Headline Feed Tests

"on":
  pull_request:
    paths:
      - "apps_script/**"
      - ".github/workflows/apps-script-headline-feed.yml"
  push:
    branches: [main]
    paths:
      - "apps_script/**"
      - ".github/workflows/apps-script-headline-feed.yml"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  headline-feed-tests:
    name: headline_feed 회귀 테스트 (node --test)
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "20"
      - run: node --test apps_script/
```

## 이 모듈이 하지 않는 것

- 차단하는 사이트를 뚫지 않습니다(프록시·우회 없음). 막히면 사유를 남기고 대체 피드로 넘어갑니다.
- 지표(10Y·VIX·나스닥·WTI·HY) 수집은 건드리지 않습니다. 이번 실패는 헤드라인 단계 한정입니다.
- 앱스 스크립트 트리거·프로젝트를 배포하지 않습니다. 설치는 위 3단계를 사람이 합니다.

## 같은 폴더의 다른 모듈

- `daily_market_raw.gs` — 지표 5줄(10Y·VIX·나스닥·WTI·HY)의 날짜 괴리(FRED 공표 지연) 수정.
  설명·설치 절차는 [`DAILY_MARKET_RAW.md`](DAILY_MARKET_RAW.md).
