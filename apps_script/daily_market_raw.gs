/**
 * daily_market_raw.gs — v1.0.0
 * =========================================================================
 * Daily_Market_Raw 지표 5종 수집 모듈 (EDT_UNIVERS Apps Script)
 *
 * 배경 (2026-12-22 실측)
 *   Daily_Market_Raw 의 지표 5줄은 모두 FRED fredgraph.csv 의 **마지막 관측치**를
 *   observation_date 와 함께 그대로 옮겨 적고 있었다. 2026-12-22 06:56 KST
 *   (= 12-21 16:56 ET, 미국 정규장 마감 56분 뒤) 수집분 기준:
 *     · DGS10        4.98     (2026-12-18)  FRED 업데이트 12-21 15:17 CST
 *     · VIXCLS       17.39    (2026-12-18)  FRED 업데이트 12-21 08:37 CST
 *     · NASDAQCOM    24888.18 (2026-12-18)  FRED 업데이트 12-18 22:40 CST
 *     · DCOILWTICO   77.73    (2026-12-15)  FRED 업데이트 12-16 14:35 CST (다음 공표 12-23)
 *     · BAMLH0A0HYM2 3.65     (2026-12-18)  FRED 업데이트 12-21 09:10 CST
 *   즉 날짜 계산 버그가 아니라, FRED 일별 시리즈가 **장 마감 뒤 다음 영업일(또는
 *   EIA 주간 공표일)에야** 갱신되는 소스 구조 때문에 생긴 괴리다. 수집 시각을
 *   옮겨도 FRED 인용을 유지하는 한 해결되지 않는다.
 *
 * 원칙
 *   1. 시세 4종(^TNX, ^VIX, ^IXIC, CL=F)은 장 마감 뒤 확정 일봉을 바로 주는
 *      Yahoo Finance chart API(v8) 에서 읽는다 (저장소 '황소 vs 곰' 파이프라인과
 *      같은 소스·검증 규칙: regularMarketTime 이 정규 마감 뒤인지 함께 본다).
 *   2. FRED 는 ① Yahoo 실패·지연 시 폴백 ② 같은 날짜면 Yahoo 우선 ③ 하이일드
 *      스프레드(BAMLH0A0HYM2 — Yahoo 대체 없음) 의 단일 소스로만 쓴다.
 *   3. "확정 봉" 만 쓴다:
 *        - 종가(close)가 null/0 이하인 봉은 건너뛴다.
 *        - 지금이 미국 ET 기준 같은 날이고 16:00 ET 전이면 그 날 봉은 장중(미완성)이다.
 *        - 봉 시각이 지금으로부터 6시간 이내이면 진행 중인 봉으로 본다(선물 야간 세션 라이브 봉).
 *   4. 괄호 안 날짜는 **항상 값의 실제 미국 거래일(ET)** 이다. 오늘 날짜로 거짓 라벨을 붙이지 않는다.
 *   5. 어떤 경우에도 throw 하지 않는다. 전부 실패하면 ScriptProperties 직전 성공분으로 대체한다.
 *
 * 사용 (EDT_UNIVERS 의 지표 5줄을 아래로 교체)
 *   var dmr = buildDailyMarketRawLines_();
 *   // dmr.header  → "[Daily Market Raw - 2026-12-22 07:30 KST 수집 / 괄호 안은 값의 미국 기준일]"
 *   // dmr.lines   → ["- 10년물 국채금리(TNX) (2026-12-21) : 5.01", ...]
 *   자세한 설치 절차: apps_script/DAILY_MARKET_RAW.md
 * =========================================================================
 */

var DMR_VERSION = '1.0.0';
var DMR_CACHE_KEY = 'DMR_LAST_GOOD';

/** 미국 정규장 마감 시각 (ET 기준 분) */
var DMR_REGULAR_CLOSE_MINUTES = 16 * 60;

/** 봉 시각이 지금보다 이보다 최근이면 진행 중인 봉으로 본다 (선물 야간 세션 등) */
var DMR_MIN_BAR_AGE_MS = 6 * 60 * 60 * 1000;

/**
 * 지표 정의 — 순서가 Daily_Market_Raw 본문의 줄 순서다.
 *   yahoo: Yahoo chart 심볼 (null 이면 Yahoo 미사용)
 *   fred : FRED 시리즈 ID (폴백 / 하이일드 스프레드 단일 소스)
 * WTI 는 기존 FRED 현물(DCOILWTICO, EIA 주간 지연)에서 WTI 선물(CL=F) 일봉으로
 * 기준이 바뀐다. 현물 기준을 유지하려면 WTI 줄의 yahoo 를 null 로 두면 된다.
 */
var DMR_METRICS = [
  { key: 'TNX', label: '10년물 국채금리(TNX)', yahoo: '^TNX',  fred: 'DGS10',        decimals: 2 },
  { key: 'VIX', label: 'VIX 지수',            yahoo: '^VIX',  fred: 'VIXCLS',       decimals: 2 },
  { key: 'NDX', label: '나스닥 종가',          yahoo: '^IXIC', fred: 'NASDAQCOM',    decimals: 2 },
  { key: 'WTI', label: 'WTI 유가',            yahoo: 'CL=F',  fred: 'DCOILWTICO',   decimals: 2 },
  { key: 'HY',  label: '하이일드 스프레드',     yahoo: null,    fred: 'BAMLH0A0HYM2', decimals: 2 }
];

var DMR_DEFAULTS = {
  maxAttempts: 3,
  retryDelayMs: 800,
  yahooIntervalMs: 1200,
  userAgent: 'Mozilla/5.0 (compatible; EDT-UNIVERS/daily_market_raw ' + DMR_VERSION + ')'
};

/* ------------------------------------------------------------------ *
 * 0. 옵션·시간 도우미
 * ------------------------------------------------------------------ */

function dmr_mergeOpts_(opts) {
  var o = {};
  for (var k in DMR_DEFAULTS) if (DMR_DEFAULTS.hasOwnProperty(k)) o[k] = DMR_DEFAULTS[k];
  if (opts) for (var k2 in opts) if (opts.hasOwnProperty(k2)) o[k2] = opts[k2];
  if (typeof o.nowMs !== 'number' || !isFinite(o.nowMs)) o.nowMs = new Date().getTime();
  return o;
}

function dmr_intlParts_(ms, timeZone) {
  var fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: timeZone,
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  var parts = fmt.formatToParts(new Date(ms));
  var out = { year: '', month: '', day: '', hour: '', minute: '' };
  for (var i = 0; i < parts.length; i++) {
    var t = parts[i].type;
    if (out.hasOwnProperty(t)) out[t] = parts[i].value;
  }
  return out;
}

/** epoch ms → 미국 동부(ET) 날짜·분 */
function dmr_etParts_(ms) {
  var p = dmr_intlParts_(ms, 'America/New_York');
  var h = Number(p.hour) % 24;
  return { date: p.year + '-' + p.month + '-' + p.day, minutes: h * 60 + Number(p.minute) };
}

/** epoch ms → "YYYY-MM-DD HH:mm" (Asia/Seoul) */
function dmr_kstDateTime_(ms) {
  var p = dmr_intlParts_(ms, 'Asia/Seoul');
  var h = Number(p.hour) % 24;
  var hh = (h < 10 ? '0' : '') + h;
  return p.year + '-' + p.month + '-' + p.day + ' ' + hh + ':' + p.minute;
}

/** 'YYYY-MM-DD' 에 일수를 더한다 (UTC 달력 연산) */
function dmr_dateAddDays_(dateStr, days) {
  var a = String(dateStr).split('-');
  var d = new Date(Date.UTC(Number(a[0]), Number(a[1]) - 1, Number(a[2])));
  d.setUTCDate(d.getUTCDate() + days);
  var y = d.getUTCFullYear();
  var m = ('0' + (d.getUTCMonth() + 1)).slice(-2);
  var dd = ('0' + d.getUTCDate()).slice(-2);
  return y + '-' + m + '-' + dd;
}

function dmr_sleep_(ms, opts) {
  if (!ms || ms <= 0) return;
  if (opts && typeof opts.sleepImpl === 'function') { opts.sleepImpl(ms); return; }
  if (typeof Utilities !== 'undefined' && Utilities.sleep) { Utilities.sleep(ms); return; }
  var end = Date.now() + ms;
  while (Date.now() < end) { /* Node 테스트 전용 busy wait */ }
}

/* ------------------------------------------------------------------ *
 * 1. HTTP 응답 해석
 * ------------------------------------------------------------------ */

function dmr_readResponse_(resp) {
  var status = 0, body = '';
  try { status = Number(resp.getResponseCode()); } catch (e) { status = 0; }
  try { body = String(resp.getContentText() || ''); } catch (e2) { body = ''; }
  return { status: status, body: body };
}

function dmr_defaultFetch_(url, opts, accept) {
  return UrlFetchApp.fetch(url, {
    muteHttpExceptions: true,
    followRedirects: true,
    validateHttpsCertificates: true,
    headers: { 'User-Agent': opts.userAgent, 'Accept': accept || '*/*' }
  });
}

/**
 * GET 후 본문 텍스트. 5xx·429·네트워크 오류는 재시도, 나머지 4xx 는 즉시 중단.
 * @return {{ok:boolean, status:number, body:string, reason:string}}
 */
function dmr_fetchText_(url, opts, accept) {
  var o = dmr_mergeOpts_(opts);
  var fetchImpl = o.fetchImpl || dmr_defaultFetch_;
  var lastReason = 'network_error';

  for (var attempt = 1; attempt <= o.maxAttempts; attempt++) {
    try {
      var resp = fetchImpl(url, o, accept);
      var read = dmr_readResponse_(resp);
      if (read.status === 200) return { ok: true, status: 200, body: read.body, reason: 'ok' };
      lastReason = 'http_' + read.status;
      if (read.status >= 400 && read.status < 500 && read.status !== 429) break;
      if (attempt < o.maxAttempts) dmr_sleep_(o.retryDelayMs * attempt, o);
    } catch (e) {
      lastReason = 'network_error';
      if (attempt < o.maxAttempts) dmr_sleep_(o.retryDelayMs * attempt, o);
    }
  }
  return { ok: false, status: 0, body: '', reason: lastReason };
}

/* ------------------------------------------------------------------ *
 * 2. Yahoo Finance chart API
 * ------------------------------------------------------------------ */

/**
 * 일봉 배열에서 마지막 "확정" 봉을 고른다.
 *   · close 가 null/빈값/0 이하인 봉은 건너뛴다.
 *   · 오늘(ET) 봉인데 지금이 16:00 ET 전이면 장중 봉 → 건너뛴다.
 *   · 봉 시각이 지금으로부터 DMR_MIN_BAR_AGE_MS(6h) 이내면 진행 중인 봉 → 건너뛴다.
 * @return {{date:string, close:number}|null}
 */
function dmr_pickLastSettledBar_(timestamps, closes, nowMs) {
  if (!timestamps || !timestamps.length || !closes) return null;
  var nowET = dmr_etParts_(nowMs);
  for (var i = timestamps.length - 1; i >= 0; i--) {
    var c = closes[i];
    if (c === null || c === undefined || c === '') continue;
    var n = Number(c);
    if (!isFinite(n) || n <= 0) continue;
    var t = Number(timestamps[i]);
    if (!isFinite(t) || t <= 0) continue;

    var barMs = t * 1000;
    var barET = dmr_etParts_(barMs);
    if (barET.date === nowET.date && nowET.minutes < DMR_REGULAR_CLOSE_MINUTES) continue;
    if (nowMs - barMs < DMR_MIN_BAR_AGE_MS) continue;

    return { date: barET.date, close: n };
  }
  return null;
}

/** Yahoo chart v8 JSON 응답 → 마지막 확정 일봉 */
function dmr_parseYahooChart_(body, nowMs) {
  var json;
  try { json = JSON.parse(String(body)); } catch (e) { return { ok: false, reason: 'json_parse' }; }
  var chart = json && json.chart;
  if (!chart) return { ok: false, reason: 'yahoo_bad_shape' };
  if (chart.error) return { ok: false, reason: 'yahoo_error' };
  var result = chart.result;
  if (!result || !result.length) return { ok: false, reason: 'yahoo_empty' };

  var r = result[0] || {};
  var ts = r.timestamp || [];
  var q = r.indicators && r.indicators.quote && r.indicators.quote[0];
  var closes = (q && q.close) ? q.close : [];
  var bar = dmr_pickLastSettledBar_(ts, closes, nowMs);
  if (!bar) return { ok: false, reason: 'no_settled_bar' };
  return { ok: true, date: bar.date, value: bar.close };
}

function dmr_fetchYahoo_(symbol, nowMs, opts) {
  var url = 'https://query1.finance.yahoo.com/v8/finance/chart/' +
    encodeURIComponent(symbol) + '?range=1mo&interval=1d';
  var res = dmr_fetchText_(url, opts, 'application/json, text/plain, */*');
  if (!res.ok) return { ok: false, reason: 'yahoo_' + res.reason };
  var parsed = dmr_parseYahooChart_(res.body, nowMs);
  if (!parsed.ok) return parsed;
  return { ok: true, date: parsed.date, value: parsed.value, source: 'yahoo' };
}

/* ------------------------------------------------------------------ *
 * 3. FRED fredgraph.csv (폴백 · 하이일드 스프레드)
 * ------------------------------------------------------------------ */

/** fredgraph.csv → 마지막 유효 관측치 (빈칸·'.' 행은 건너뛴다) */
function dmr_parseFredCsv_(body) {
  var lines = String(body || '').split(/\r?\n/);
  var out = null;
  for (var i = 1; i < lines.length; i++) {
    var line = lines[i].replace(/^\s+|\s+$/g, '');
    if (!line) continue;
    var cols = line.split(',');
    if (cols.length < 2) continue;
    var d = cols[0].replace(/^\s+|\s+$/g, '');
    var v = cols[1].replace(/^\s+|\s+$/g, '');
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) continue;
    if (v === '' || v === '.' || v === 'NaN') continue;
    var n = Number(v);
    if (!isFinite(n)) continue;
    out = { date: d, value: n };
  }
  return out;
}

function dmr_fetchFred_(seriesId, nowMs, opts) {
  var et = dmr_etParts_(nowMs);
  // 전체 시리즈(DGS10 1.6만행)를 받지 않도록 최근 45일만 요청한다
  var url = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=' + encodeURIComponent(seriesId) +
    '&cosd=' + dmr_dateAddDays_(et.date, -45) + '&coed=' + dmr_dateAddDays_(et.date, 1);
  var res = dmr_fetchText_(url, opts, 'text/csv, text/plain, */*');
  if (!res.ok) return { ok: false, reason: 'fred_' + res.reason };
  var obs = dmr_parseFredCsv_(res.body);
  if (!obs) return { ok: false, reason: 'fred_no_observation' };
  return { ok: true, date: obs.date, value: obs.value, source: 'fred' };
}

/* ------------------------------------------------------------------ *
 * 4. 소스 선택 · 본문 렌더링
 * ------------------------------------------------------------------ */

/** Yahoo 와 FRED 중 기준일이 더 최신인 쪽. 같으면 Yahoo. */
function dmr_choose_(yahoo, fred) {
  var yOk = !!(yahoo && yahoo.ok);
  var fOk = !!(fred && fred.ok);
  if (yOk && fOk) {
    if (yahoo.date >= fred.date) return { ok: true, date: yahoo.date, value: yahoo.value, source: 'yahoo' };
    return { ok: true, date: fred.date, value: fred.value, source: 'fred' };
  }
  if (yOk) return { ok: true, date: yahoo.date, value: yahoo.value, source: 'yahoo' };
  if (fOk) return { ok: true, date: fred.date, value: fred.value, source: 'fred' };
  var yReason = (yahoo && yahoo.reason) ? ('yahoo:' + yahoo.reason) : '';
  var fReason = (fred && fred.reason) ? ('fred:' + fred.reason) : '';
  var reason = [yReason, fReason].filter(function (x) { return !!x; }).join(',');
  return { ok: false, reason: reason || 'no_source' };
}

function dmr_renderLine_(metric, r, usedCache) {
  if (r && r.ok) {
    var text = '- ' + metric.label + ' (' + r.date + ') : ' + Number(r.value).toFixed(metric.decimals);
    if (usedCache) text += ' (직전 수집분)';
    return text;
  }
  return '- ' + metric.label + ' : 수집 실패 (' + ((r && r.reason) ? r.reason : 'unknown') + ')';
}

function dmr_buildHeader_(nowMs) {
  return '[Daily Market Raw - ' + dmr_kstDateTime_(nowMs) + ' KST 수집 / 괄호 안은 값의 미국 기준일]';
}

/* ------------------------------------------------------------------ *
 * 5. 메인
 * ------------------------------------------------------------------ */

function dmrDefaultCache_() {
  if (typeof PropertiesService === 'undefined') return null;
  var props;
  try { props = PropertiesService.getScriptProperties(); } catch (e) { return null; }
  return {
    get: function () {
      try {
        var raw = props.getProperty(DMR_CACHE_KEY);
        if (!raw) return {};
        var obj = JSON.parse(raw);
        return (obj && typeof obj === 'object') ? obj : {};
      } catch (e2) { return {}; }
    },
    set: function (obj) {
      try { props.setProperty(DMR_CACHE_KEY, JSON.stringify(obj)); } catch (e3) { /* 캐시 실패가 수집을 막지 않는다 */ }
    }
  };
}

/**
 * Daily_Market_Raw 지표 5줄을 만든다. throw 하지 않는다.
 *
 * @param {Object} [opts]  { nowMs, fetchImpl, sleepImpl, maxAttempts, retryDelayMs, yahooIntervalMs, metrics }
 * @param {{get:function,set:function}} [cache]  생략하면 ScriptProperties(DMR_LAST_GOOD) 사용
 * @return {{ok:boolean, version:string, collectedAtKst:string, header:string, lines:string[], metrics:Object[], usedCache:boolean}}
 */
function buildDailyMarketRawLines_(opts, cache) {
  var o = dmr_mergeOpts_(opts);
  var nowMs = o.nowMs;
  var cacheAdapter = (cache === undefined) ? dmrDefaultCache_() : cache;

  var cached = {};
  if (cacheAdapter && cacheAdapter.get) {
    try { cached = cacheAdapter.get() || {}; } catch (e) { cached = {}; }
  }

  var list = o.metrics || DMR_METRICS;
  var yahooCalls = 0;
  for (var k = 0; k < list.length; k++) if (list[k].yahoo) yahooCalls++;

  var lines = [];
  var metrics = [];
  var fresh = {};
  var anyFresh = false;
  var anyCache = false;

  for (var i = 0; i < list.length; i++) {
    var m = list[i];
    var y = null;
    if (m.yahoo) {
      y = dmr_fetchYahoo_(m.yahoo, nowMs, o);
      yahooCalls--;
      if (yahooCalls > 0 && o.yahooIntervalMs > 0) dmr_sleep_(o.yahooIntervalMs, o);
    }
    var f = dmr_fetchFred_(m.fred, nowMs, o);
    var r = dmr_choose_(y, f);

    var usedCache = false;
    if (!r.ok) {
      var c = cached[m.key];
      if (c && c.date && typeof c.value === 'number' && isFinite(c.value)) {
        r = { ok: true, date: c.date, value: c.value, source: String(c.source || 'cache') };
        usedCache = true;
        anyCache = true;
      }
    } else {
      fresh[m.key] = { date: r.date, value: r.value, source: r.source };
      anyFresh = true;
    }

    var line = dmr_renderLine_(m, r, usedCache);
    lines.push(line);
    metrics.push({
      key: m.key,
      label: m.label,
      ok: !!r.ok,
      date: r.ok ? r.date : '',
      value: r.ok ? r.value : null,
      source: r.ok ? r.source : '',
      reason: r.ok ? '' : (r.reason || 'unknown'),
      usedCache: usedCache,
      line: line
    });
  }

  if (anyFresh && cacheAdapter && cacheAdapter.set) {
    var merged = {};
    for (var ck in cached) if (cached.hasOwnProperty(ck)) merged[ck] = cached[ck];
    for (var fk in fresh) if (fresh.hasOwnProperty(fk)) merged[fk] = fresh[fk];
    try { cacheAdapter.set(merged); } catch (e2) { /* 캐시 저장 실패는 무시 */ }
  }

  return {
    ok: anyFresh,
    version: DMR_VERSION,
    collectedAtKst: dmr_kstDateTime_(nowMs),
    header: dmr_buildHeader_(nowMs),
    lines: lines,
    metrics: metrics,
    usedCache: anyCache
  };
}
