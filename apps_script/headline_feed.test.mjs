/**
 * headline_feed.test.mjs — headline_feed.gs 회귀 테스트 (node --test)
 *
 * 실행
 *   node --test apps_script/
 *
 * 검증 범위
 *   · Daily_Market_Raw 에서 실제로 난 SAXParseException 계열(HTML 본문을 XML 파서에 넘김)의 재발 차단
 *   · 피드 1건 실패가 전체 헤드라인을 비우지 않는지 (부분 실패 허용)
 *   · 전부 실패 시 last-good 캐시 대체 + 사유 표기 (본문이 비지 않는지)
 *
 * 픽스처
 *   fixtures/google_news_rss_sample.xml — 2026-12-14 03:35Z Google News RSS 실제 응답(2건으로 절단)
 *   fixtures/cloudflare_block.html      — 2026-12-14 03:35Z 한국경제 RSS 요청 시 실제 수신한 403 HTML
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
const source = readFileSync(here('./headline_feed.gs'), 'utf8');

/** .gs 를 Apps Script 와 같은 전역 함수 문맥으로 적재 */
function loadModule(extraGlobals = {}) {
  const sandbox = {
    console,
    JSON,
    RegExp,
    Date,
    String,
    Number,
    Object,
    Array,
    parseInt,
    ...extraGlobals,
  };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(source, ctx, { filename: 'headline_feed.gs' });
  return ctx;
}

/** UrlFetchApp 응답 대역 */
function fakeResponse({ status = 200, contentType = 'text/xml; charset=utf-8', body = '' }) {
  return {
    getResponseCode: () => status,
    getHeaders: () => ({ 'Content-Type': contentType }),
    getContentText: () => body,
  };
}

const RSS = readFileSync(here('./fixtures/google_news_rss_sample.xml'), 'utf8');
const BLOCKED_HTML = readFileSync(here('./fixtures/cloudflare_block.html'), 'utf8');

test('sniff: 차단 HTML 은 html 로 판정한다 (SAXParseException 원인 차단)', () => {
  const ctx = loadModule();
  assert.equal(ctx.hlf_sniff_(BLOCKED_HTML, 'text/html; charset=UTF-8'), 'html');
});

test('sniff: 실제 Google News RSS 는 xml 로 판정한다', () => {
  const ctx = loadModule();
  assert.equal(ctx.hlf_sniff_(RSS, 'application/xml; charset=utf-8'), 'xml');
});

test('sniff: 선두 BOM 이 있어도 xml 로 판정한다', () => {
  const ctx = loadModule();
  assert.equal(ctx.hlf_sniff_('\uFEFF' + RSS, 'application/xml'), 'xml');
});

test('sniff: 빈 본문은 empty', () => {
  const ctx = loadModule();
  assert.equal(ctx.hlf_sniff_('', 'application/xml'), 'empty');
});

test('extractTitles_: 실제 RSS 에서 제목을 뽑고 엔티티를 해제한다', () => {
  const ctx = loadModule();
  const titles = ctx.hlf_extractTitles_(RSS, 5);
  assert.equal(titles.length, 2);
  for (const t of titles) {
    assert.ok(t.length > 0);
    assert.ok(!t.includes('&amp;'), '엔티티가 남아 있으면 안 된다: ' + t);
    assert.ok(!t.includes('<'), '태그가 남아 있으면 안 된다: ' + t);
  }
});

test('extractTitles_: CDATA·수치 엔티티를 해제한다', () => {
  const ctx = loadModule();
  const xml =
    '<rss><channel>' +
    '<item><title><![CDATA[금리 &#38; 환율 <b>급등</b>]]></title></item>' +
    '<item><title>A &amp; B &#x2014; C</title></item>' +
    '</channel></rss>';
  const titles = [...ctx.hlf_extractTitles_(xml, 5)];
  assert.deepEqual(titles, ['금리 & 환율 급등', 'A & B — C']);
});

test('fetchFeed_: status 200 이어도 HTML 이면 파서에 넘기지 않고 사유를 남긴다', () => {
  const ctx = loadModule();
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 1,
    fetchImpl: () => fakeResponse({ status: 200, contentType: 'text/html; charset=UTF-8', body: BLOCKED_HTML }),
  });
  assert.equal(res.ok, false);
  assert.equal(res.reason, 'html_response_200');
  assert.equal(res.titles.length, 0);
});

test('fetchFeed_: 403 차단 페이지는 html_response_403 으로 기록한다', () => {
  const ctx = loadModule();
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 3,
    retryDelayMs: 1,
    fetchImpl: () => fakeResponse({ status: 403, contentType: 'text/html; charset=UTF-8', body: BLOCKED_HTML }),
  });
  assert.equal(res.ok, false);
  assert.equal(res.reason, 'html_response_403');
});

test('fetchFeed_: 500 은 재시도하고 성공하면 헤드라인을 얻는다', () => {
  const ctx = loadModule();
  let calls = 0;
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 3,
    retryDelayMs: 1,
    fetchImpl: () => {
      calls += 1;
      if (calls === 1) return fakeResponse({ status: 500, body: 'gateway error' });
      return fakeResponse({ status: 200, body: RSS });
    },
  });
  assert.equal(calls, 2, '2번째 시도에서 성공해야 한다');
  assert.equal(res.ok, true);
  assert.equal(res.titles.length, 2);
});

test('fetchFeed_: 404 는 재시도하지 않는다', () => {
  const ctx = loadModule();
  let calls = 0;
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 3,
    retryDelayMs: 1,
    fetchImpl: () => { calls += 1; return fakeResponse({ status: 404, body: 'not found' }); },
  });
  assert.equal(calls, 1);
  assert.equal(res.reason, 'http_404');
});

test('fetchFeed_: 네트워크 예외는 throw 하지 않고 network_error 로 끝난다', () => {
  const ctx = loadModule();
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 2,
    retryDelayMs: 1,
    fetchImpl: () => { throw new Error('DNS failure'); },
  });
  assert.equal(res.ok, false);
  assert.equal(res.reason, 'network_error');
});

test('fetchFeed_: 제목이 없는 XML 은 no_items', () => {
  const ctx = loadModule();
  const res = ctx.hlf_fetchFeed_('https://example.test/feed', {
    maxAttempts: 1,
    fetchImpl: () => fakeResponse({ status: 200, body: '<?xml version="1.0"?><rss><channel></channel></rss>' }),
  });
  assert.equal(res.ok, false);
  assert.equal(res.reason, 'no_items');
});

test('collectHeadlines_: 피드 하나가 HTML 로 막혀도 나머지 피드 결과를 살린다', () => {
  const ctx = loadModule();
  const res = ctx.collectHeadlines_(
    ['https://blocked.test/rss', 'https://news.google.com/rss/search?q=x'],
    null,
    {
      retryDelayMs: 1,
      fetchImpl: (url) =>
        url.indexOf('blocked') !== -1
          ? fakeResponse({ status: 403, contentType: 'text/html', body: BLOCKED_HTML })
          : fakeResponse({ status: 200, body: RSS }),
    },
  );
  assert.equal(res.ok, true);
  assert.equal(res.headlines.length, 2);
  assert.equal(res.usedCache, false);
  assert.equal(res.results[0].reason, 'html_response_403');
});

test('collectHeadlines_: 전부 실패하면 직전 성공분(last-good)으로 대체한다', () => {
  const ctx = loadModule();
  const store = { value: null };
  const cache = {
    get: () => (store.value ? JSON.parse(store.value) : []),
    set: (arr) => { store.value = JSON.stringify(arr); },
  };

  // 1회차: 성공 → 캐시 저장
  const first = ctx.collectHeadlines_(['https://ok.test/rss'], cache, {
    retryDelayMs: 1,
    fetchImpl: () => fakeResponse({ status: 200, body: RSS }),
  });
  assert.equal(first.ok, true);
  assert.ok(store.value, '성공 시 캐시에 저장되어야 한다');

  // 2회차: 전부 실패 → 캐시 사용
  const second = ctx.collectHeadlines_(['https://ok.test/rss'], cache, {
    retryDelayMs: 1,
    fetchImpl: () => fakeResponse({ status: 403, contentType: 'text/html', body: BLOCKED_HTML }),
  });
  assert.equal(second.ok, false);
  assert.equal(second.usedCache, true);
  assert.equal(second.headlines.length, 2);
  assert.equal(second.reasonSummary, 'html_response_403@1');
});

test('renderMarketContextLines_: 실패만 있으면 사유 한 줄, 스택트레이스를 넣지 않는다', () => {
  const ctx = loadModule();
  const lines = ctx.renderMarketContextLines_({
    ok: false,
    headlines: [],
    usedCache: false,
    reasonSummary: 'html_response_403@1',
  });
  assert.equal(lines.length, 1);
  assert.equal(lines[0], '- 헤드라인 수집 실패: html_response_403@1');
  assert.ok(!/SAXParseException|org\.xml/.test(lines[0]));
});

test('renderMarketContextLines_: 캐시 대체 시 사유와 헤드라인을 함께 표기한다', () => {
  const ctx = loadModule();
  const lines = ctx.renderMarketContextLines_({
    ok: false,
    headlines: ['A', 'B'],
    usedCache: true,
    reasonSummary: 'html_response_403@1',
  });
  assert.equal(lines.length, 3);
  assert.match(lines[0], /직전 성공 수집분으로 대체/);
  assert.equal(lines[1], '- A');
  assert.equal(lines[2], '- B');
});

test('collectHeadlines_: limitTotal 을 넘기지 않는다', () => {
  const ctx = loadModule();
  const res = ctx.collectHeadlines_(['https://ok.test/rss'], null, {
    limitTotal: 1,
    retryDelayMs: 1,
    fetchImpl: () => fakeResponse({ status: 200, body: RSS }),
  });
  assert.equal(res.headlines.length, 1);
});

test('collectHeadlines_: 설정된 피드가 없어도 throw 하지 않는다', () => {
  const ctx = loadModule();
  const res = ctx.collectHeadlines_([], null, {});
  assert.equal(res.ok, false);
  assert.equal(res.reasonSummary, 'no_feed_configured');
  assert.equal(res.headlines.length, 0);
});
