/**
 * daily_market_raw.test.mjs — daily_market_raw.gs 회귀 테스트 (node --test)
 *
 * 실행
 *   node --test apps_script/
 *
 * 검증 범위
 *   · 2026-12-22 06:56 KST 수집분의 날짜 괴리(FRED 지연)를 Yahoo 확정 일봉으로 교체했을 때
 *     직전 미국 세션(2026-12-21) 기준일이 찍히는지
 *   · 장중 미완성 봉(16:00 ET 전) · 종가 null 봉 · 라이브 봉(6h 이내)을 건너뛰는지
 *   · Yahoo 실패 시 FRED 폴백이 기존 값(12-18 기준)을 그대로 재현하는지
 *   · 전부 실패 시 ScriptProperties 직전 성공분 대체 + '직전 수집분' 표기
 *   · 본문 줄 형식이 기존 Daily_Market_Raw 와 같은지
 *     ("- 10년물 국채금리(TNX) (2026-12-18) : 4.98")
 *
 * 픽스처 (2026-12-22 02:49Z 실제 응답을 그대로 저장)
 *   fixtures/yahoo_chart_TNX_2026-12-22.json   query1.finance.yahoo.com v8 chart ^TNX (1mo, 1d)
 *   fixtures/yahoo_chart_VIX_2026-12-22.json   ^VIX
 *   fixtures/yahoo_chart_IXIC_2026-12-22.json  ^IXIC
 *   fixtures/yahoo_chart_CL_2026-12-22.json    CL=F
 *   fixtures/fred_DGS10_2026-12-22.csv          fredgraph.csv?id=DGS10
 *   fixtures/fred_VIXCLS_2026-12-22.csv         VIXCLS
 *   fixtures/fred_NASDAQCOM_2026-12-22.csv      NASDAQCOM
 *   fixtures/fred_DCOILWTICO_2026-12-22.csv     DCOILWTICO
 *   fixtures/fred_BAMLH0A0HYM2_2026-12-22.csv   BAMLH0A0HYM2
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
const source = readFileSync(here('./daily_market_raw.gs'), 'utf8');

function loadModule() {
  const sandbox = {
    console, JSON, RegExp, Date, String, Number, Object, Array, Math, Intl,
    isFinite, parseInt, parseFloat, encodeURIComponent,
  };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(source, ctx, { filename: 'daily_market_raw.gs' });
  return ctx;
}

function fakeResponse({ status = 200, body = '' }) {
  return {
    getResponseCode: () => status,
    getHeaders: () => ({ 'Content-Type': 'text/plain' }),
    getContentText: () => body,
  };
}

const FIX = {
  '^TNX': readFileSync(here('./fixtures/yahoo_chart_TNX_2026-12-22.json'), 'utf8'),
  '^VIX': readFileSync(here('./fixtures/yahoo_chart_VIX_2026-12-22.json'), 'utf8'),
  '^IXIC': readFileSync(here('./fixtures/yahoo_chart_IXIC_2026-12-22.json'), 'utf8'),
  'CL=F': readFileSync(here('./fixtures/yahoo_chart_CL_2026-12-22.json'), 'utf8'),
};
const FRED = {
  DGS10: readFileSync(here('./fixtures/fred_DGS10_2026-12-22.csv'), 'utf8'),
  VIXCLS: readFileSync(here('./fixtures/fred_VIXCLS_2026-12-22.csv'), 'utf8'),
  NASDAQCOM: readFileSync(here('./fixtures/fred_NASDAQCOM_2026-12-22.csv'), 'utf8'),
  DCOILWTICO: readFileSync(here('./fixtures/fred_DCOILWTICO_2026-12-22.csv'), 'utf8'),
  BAMLH0A0HYM2: readFileSync(here('./fixtures/fred_BAMLH0A0HYM2_2026-12-22.csv'), 'utf8'),
};

const urls = [];
function fakeFetch(url) {
  urls.push(url);
  if (url.includes('query1.finance.yahoo.com')) {
    const m = url.match(/chart\/([^?]+)\?/);
    const sym = decodeURIComponent(m ? m[1] : '');
    if (FIX[sym]) return fakeResponse({ status: 200, body: FIX[sym] });
    return fakeResponse({ status: 404, body: 'not found' });
  }
  if (url.includes('fredgraph.csv')) {
    const m = url.match(/[?&]id=([^&]+)/);
    const id = m ? decodeURIComponent(m[1]) : '';
    if (FRED[id]) return fakeResponse({ status: 200, body: FRED[id] });
    return fakeResponse({ status: 404, body: 'not found' });
  }
  return fakeResponse({ status: 404, body: 'unknown url' });
}

const ms = (y, mo, d, h = 0, mi = 0) => Date.UTC(y, mo - 1, d, h, mi, 0);

// 2026-12-22 07:30 KST (월 17:30 ET) · 06:56 KST (16:56 ET) · 월 14:00 ET(장중) · 토 17:00 ET
const NOW_0730_KST = ms(2026, 12, 21, 22, 30);
const NOW_0656_KST = ms(2026, 12, 21, 21, 56);
const NOW_MON_1400_ET = ms(2026, 12, 21, 19, 0);
const NOW_SAT_1700_ET = ms(2026, 12, 19, 22, 0);

test('et/kst 시각 변환: 02:00Z 는 전날 21:00 ET, 22:30Z 는 다음날 07:30 KST', () => {
  const ctx = loadModule();
  const et = ctx.dmr_etParts_(ms(2026, 12, 22, 2, 0));
  assert.equal(et.date, '2026-12-21');
  assert.equal(et.minutes, 21 * 60);
  assert.equal(ctx.dmr_kstDateTime_(NOW_0730_KST), '2026-12-22 07:30');
});

test('pickLastSettledBar_: 장 마감 후(월 17:30 ET)에는 12-21 확정 봉을 고른다', () => {
  const ctx = loadModule();
  const fx = JSON.parse(FIX['^TNX']).chart.result[0];
  const bar = ctx.dmr_pickLastSettledBar_(fx.timestamp, fx.indicators.quote[0].close, NOW_0730_KST);
  assert.equal(bar.date, '2026-12-21');
  assert.ok(Math.abs(bar.close - 5.01) < 0.001);
});

test('pickLastSettledBar_: 장중(월 14:00 ET)에는 당일 미완성 봉을 건너뛰고 12-18 봉을 고른다', () => {
  const ctx = loadModule();
  const fx = JSON.parse(FIX['^TNX']).chart.result[0];
  const bar = ctx.dmr_pickLastSettledBar_(fx.timestamp, fx.indicators.quote[0].close, NOW_MON_1400_ET);
  assert.equal(bar.date, '2026-12-18');
  assert.ok(Math.abs(bar.close - 4.979) < 0.001);
});

test('pickLastSettledBar_: 주말(토 17:00 ET)에는 금요일 12-18 봉이 마지막 확정 봉이다', () => {
  const ctx = loadModule();
  const fx = JSON.parse(FIX['^VIX']).chart.result[0];
  const bar = ctx.dmr_pickLastSettledBar_(fx.timestamp, fx.indicators.quote[0].close, NOW_SAT_1700_ET);
  assert.equal(bar.date, '2026-12-18');
  assert.ok(Math.abs(bar.close - 17.39) < 0.001);
});

test('pickLastSettledBar_: CL=F 는 종가 null 봉(12-21)과 라이브 야간 봉(6h 이내)을 건너뛴다', () => {
  const ctx = loadModule();
  const fx = JSON.parse(FIX['CL=F']).chart.result[0];
  const bar = ctx.dmr_pickLastSettledBar_(fx.timestamp, fx.indicators.quote[0].close, ms(2026, 12, 22, 2, 50));
  assert.equal(bar.date, '2026-12-18');
  assert.ok(Math.abs(bar.close - 81.25) < 0.001);
});

test('parseYahooChart_: 픽스처 4종의 마지막 확정 봉 날짜·종가', () => {
  const ctx = loadModule();
  const tnx = ctx.dmr_parseYahooChart_(FIX['^TNX'], NOW_0730_KST);
  const vix = ctx.dmr_parseYahooChart_(FIX['^VIX'], NOW_0730_KST);
  const ixic = ctx.dmr_parseYahooChart_(FIX['^IXIC'], NOW_0730_KST);
  assert.deepEqual({ ok: tnx.ok, date: tnx.date, value: Number(tnx.value.toFixed(2)) }, { ok: true, date: '2026-12-21', value: 5.01 });
  assert.deepEqual({ ok: vix.ok, date: vix.date, value: Number(vix.value.toFixed(2)) }, { ok: true, date: '2026-12-21', value: 17.0 });
  assert.deepEqual({ ok: ixic.ok, date: ixic.date, value: Number(ixic.value.toFixed(2)) }, { ok: true, date: '2026-12-21', value: 25017.28 });
});

test('parseYahooChart_: HTML 오류 페이지·빈 결과는 ok:false 로 끝난다(throw 금지)', () => {
  const ctx = loadModule();
  assert.equal(ctx.dmr_parseYahooChart_('<html>blocked</html>', NOW_0730_KST).reason, 'json_parse');
  assert.equal(ctx.dmr_parseYahooChart_('{"chart":{"result":null,"error":{"code":"Not Found"}}}', NOW_0730_KST).reason, 'yahoo_error');
  assert.equal(ctx.dmr_parseYahooChart_('{"chart":{"result":[]}}', NOW_0730_KST).reason, 'yahoo_empty');
});

test('parseFredCsv_: 빈칸 행을 건너뛰고 마지막 관측치를 고른다', () => {
  const ctx = loadModule();
  const plain = (o) => JSON.parse(JSON.stringify(o));
  assert.deepEqual(plain(ctx.dmr_parseFredCsv_(FRED.DGS10)), { date: '2026-12-18', value: 4.98 });
  assert.deepEqual(plain(ctx.dmr_parseFredCsv_(FRED.DCOILWTICO)), { date: '2026-12-15', value: 77.73 });
  assert.deepEqual(plain(ctx.dmr_parseFredCsv_(FRED.BAMLH0A0HYM2)), { date: '2026-12-18', value: 3.65 });
  assert.equal(ctx.dmr_parseFredCsv_('observation_date,DGS10\n2026-12-18,.\n'), null);
});

test('choose_: 날짜가 더 최신인 소스, 같으면 Yahoo, Yahoo 실패 시 FRED', () => {
  const ctx = loadModule();
  const y = { ok: true, date: '2026-12-21', value: 5.01, source: 'yahoo' };
  const f = { ok: true, date: '2026-12-18', value: 4.98, source: 'fred' };
  assert.equal(ctx.dmr_choose_(y, f).source, 'yahoo');
  assert.equal(ctx.dmr_choose_(y, f).date, '2026-12-21');
  assert.equal(ctx.dmr_choose_({ ok: true, date: '2026-12-18', value: 4.98, source: 'yahoo' }, f).source, 'yahoo');
  assert.equal(ctx.dmr_choose_({ ok: false, reason: 'yahoo_http_500' }, f).source, 'fred');
  const none = ctx.dmr_choose_({ ok: false, reason: 'yahoo_http_500' }, { ok: false, reason: 'fred_http_500' });
  assert.equal(none.ok, false);
  assert.match(none.reason, /yahoo:yahoo_http_500/);
  assert.match(none.reason, /fred:fred_http_500/);
});

test('buildDailyMarketRawLines_: 12-22 07:30 KST — 시세 4종 12-21, HY 12-18, 기존 본문 형식 그대로', () => {
  const ctx = loadModule();
  const res = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0730_KST, fetchImpl: fakeFetch, sleepImpl: () => {} }, null);
  assert.equal(res.header, '[Daily Market Raw - 2026-12-22 07:30 KST 수집 / 괄호 안은 값의 미국 기준일]');
  assert.deepEqual([...res.lines], [
    '- 10년물 국채금리(TNX) (2026-12-21) : 5.01',
    '- VIX 지수 (2026-12-21) : 17.00',
    '- 나스닥 종가 (2026-12-21) : 25017.28',
    '- WTI 유가 (2026-12-18) : 81.25',
    '- 하이일드 스프레드 (2026-12-18) : 3.65',
  ]);
  assert.equal(res.ok, true);
  assert.equal(res.usedCache, false);
});

test('buildDailyMarketRawLines_: 12-22 06:56 KST(기존 트리거 시각)에도 12-21 봉이 있으면 12-21 을 쓴다', () => {
  const ctx = loadModule();
  const res = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0656_KST, fetchImpl: fakeFetch, sleepImpl: () => {} }, null);
  assert.equal(res.header, '[Daily Market Raw - 2026-12-22 06:56 KST 수집 / 괄호 안은 값의 미국 기준일]');
  assert.equal(res.lines[0], '- 10년물 국채금리(TNX) (2026-12-21) : 5.01');
  assert.equal(res.lines[2], '- 나스닥 종가 (2026-12-21) : 25017.28');
});

test('buildDailyMarketRawLines_: Yahoo 전부 실패 시 FRED 폴백 = 현재 Daily_Market_Raw 값 재현', () => {
  const ctx = loadModule();
  const fredOnlyFetch = (url) => {
    if (url.includes('query1.finance.yahoo.com')) return fakeResponse({ status: 500, body: 'err' });
    return fakeFetch(url);
  };
  const res = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0730_KST, fetchImpl: fredOnlyFetch, sleepImpl: () => {}, retryDelayMs: 0 }, null);
  assert.deepEqual([...res.lines], [
    '- 10년물 국채금리(TNX) (2026-12-18) : 4.98',
    '- VIX 지수 (2026-12-18) : 17.39',
    '- 나스닥 종가 (2026-12-18) : 24888.18',
    '- WTI 유가 (2026-12-15) : 77.73',
    '- 하이일드 스프레드 (2026-12-18) : 3.65',
  ]);
  assert.equal(res.metrics.every((m) => m.source === 'fred'), true);
});

test('buildDailyMarketRawLines_: FRED 요청은 최근 45일 범위(cost/coed)로 제한한다', () => {
  const ctx = loadModule();
  urls.length = 0;
  ctx.buildDailyMarketRawLines_({ nowMs: NOW_0730_KST, fetchImpl: fakeFetch, sleepImpl: () => {} }, null);
  const fredUrls = urls.filter((u) => u.includes('fredgraph.csv'));
  assert.equal(fredUrls.length, 5);
  for (const u of fredUrls) {
    assert.match(u, /cosd=2026-11-06/);
    assert.match(u, /coed=2026-12-22/);
  }
  const yahooUrls = urls.filter((u) => u.includes('query1.finance.yahoo.com'));
  assert.equal(yahooUrls.length, 4);
  assert.ok(yahooUrls.some((u) => u.includes('CL%3DF')));
  assert.ok(yahooUrls.some((u) => u.includes('%5ETNX')));
});

test('buildDailyMarketRawLines_: 전부 실패하면 직전 성공분(캐시)으로 대체하고 표기를 남긴다', () => {
  const ctx = loadModule();
  const store = {};
  const cache = {
    get: () => store,
    set: (obj) => { Object.assign(store, obj); },
  };
  // 1회차 성공 → 캐시 저장
  const first = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0730_KST, fetchImpl: fakeFetch, sleepImpl: () => {} }, cache);
  assert.equal(first.ok, true);
  assert.equal(store.TNX.date, '2026-12-21');

  // 2회차 전부 실패 → 캐시 사용
  const failFetch = () => fakeResponse({ status: 503, body: 'down' });
  const second = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0656_KST, fetchImpl: failFetch, sleepImpl: () => {}, retryDelayMs: 0 }, cache);
  assert.equal(second.ok, false);
  assert.equal(second.usedCache, true);
  assert.equal(second.lines[0], '- 10년물 국채금리(TNX) (2026-12-21) : 5.01 (직전 수집분)');
  assert.equal(second.lines[4], '- 하이일드 스프레드 (2026-12-18) : 3.65 (직전 수집분)');
});

test('buildDailyMarketRawLines_: 캐시도 없이 전부 실패하면 수집 실패 줄만 남기고 throw 하지 않는다', () => {
  const ctx = loadModule();
  const failFetch = () => fakeResponse({ status: 403, body: 'blocked' });
  const res = ctx.buildDailyMarketRawLines_({ nowMs: NOW_0730_KST, fetchImpl: failFetch, sleepImpl: () => {}, retryDelayMs: 0 }, null);
  assert.equal(res.ok, false);
  assert.equal(res.lines.length, 5);
  for (const line of res.lines) assert.match(line, /수집 실패 \(/);
  assert.ok(!/SAXParseException|org\.xml/.test(res.lines.join('\n')));
});

test('buildDailyMarketRawLines_: Yahoo 호출 간격(yahooIntervalMs)을 지킨다', () => {
  const ctx = loadModule();
  const sleeps = [];
  ctx.buildDailyMarketRawLines_(
    { nowMs: NOW_0730_KST, fetchImpl: fakeFetch, sleepImpl: (ms) => sleeps.push(ms), yahooIntervalMs: 1200, maxAttempts: 1 },
    null
  );
  assert.equal(sleeps.filter((s) => s === 1200).length, 3);
});
