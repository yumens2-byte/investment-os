/**
 * headline_feed.gs — v1.0.0
 * =========================================================================
 * Daily_Market_Raw 헤드라인 수집 방어 모듈 (EDT_UNIVERS Apps Script)
 *
 * 배경 (2026-12-14 실측)
 *   Daily_Market_Raw 의 [Market Context (Headlines)] 가 아래 오류로 비어 있었다.
 *     헤드라인 수집 실패: Caught SAXException: org.xml.sax.SAXParseException;
 *       lineNumber: 52; columnNumber: 5; The element type "meta" must be
 *       terminated by the matching end-tag "</meta>".
 *   원인 계열: RSS/XML 을 받아야 하는 자리에 HTML 문서(차단·오류·안내 페이지)가
 *   들어왔고, 그대로 XmlService.parse() 에 넘겨 엄격한 SAX 파서가 실패한 것이다.
 *   <meta> 는 HTML 의 void 요소라 XML 로서는 반드시 닫혀야 하므로, 이 메시지는
 *   "본문이 HTML 이다" 라는 신호다. (status 200 + HTML 안내 페이지도 같은 결과)
 *
 * 원칙
 *   1. HTML/비XML 본문은 절대 XmlService 로 넘기지 않는다 (먼저 스니핑).
 *   2. 피드 하나가 깨져도 나머지 피드 결과는 살린다 (부분 실패 허용).
 *   3. 전부 실패하면 직전 성공분(last-good)을 쓰고, 사유만 남긴다.
 *   4. 어떤 경우에도 throw 하지 않는다 (호출부의 try/catch 에 의존하지 않음).
 *
 * 사용 (EDT_UNIVERS 의 기존 헤드라인 수집부를 아래 3줄로 교체)
 *   var hlfResult = collectHeadlines_(HLF_FEED_URLS, hlfCacheFromProperties_(), {});
 *   var ctxLines  = renderMarketContextLines_(hlfResult);
 *   // ctxLines 를 [Market Context (Headlines)] 아래에 그대로 write
 *   자세한 절차: apps_script/README.md
 * =========================================================================
 */

var HEADLINE_FEED_VERSION = '1.0.0';

/** 캐시 키 (ScriptProperties) */
var HLF_CACHE_KEY = 'HLF_LAST_GOOD';

/** 기본 옵션 */
var HLF_DEFAULTS = {
  timeoutMs: 15000,      // UrlFetchApp 요청 타임아웃
  maxAttempts: 3,        // 네트워크 오류·5xx 재시도 포함 총 시도 횟수
  retryDelayMs: 800,     // 재시도 간격
  limitPerFeed: 5,       // 피드당 헤드라인 수
  limitTotal: 8,         // 전체 헤드라인 수
  userAgent: 'Mozilla/5.0 (compatible; EDT-UNIVERS/headline_feed ' + HEADLINE_FEED_VERSION + ')'
};

/* ------------------------------------------------------------------ *
 * 1. 응답 해석
 * ------------------------------------------------------------------ */

/**
 * 응답 본문에서 XML 파싱을 방해하는 문자를 제거한다.
 * - 선두 BOM, XML 1.0 금지 제어문자, 앞뒤 공백
 */
function hlf_normalizeBody_(body) {
  var s = String(body == null ? '' : body);
  s = s.replace(/^\uFEFF/, '');
  s = s.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '');
  return s.replace(/^\s+/, '');
}

/**
 * 본문 종류 판정.
 * @return {'empty'|'html'|'json'|'xml'|'unknown'}
 */
function hlf_sniff_(body, contentType) {
  var s = hlf_normalizeBody_(body);
  var ct = String(contentType || '').toLowerCase();

  if (!s) return 'empty';

  var head = s.substring(0, 512).toLowerCase();

  // 본문이 명백히 HTML 이면 content-type 보다 본문을 믿는다.
  if (/^<!doctype\s+html/.test(head)) return 'html';
  if (/^<html[\s>]/.test(head)) return 'html';
  if (/^<head[\s>]/.test(head)) return 'html';
  // <meta> 같은 void 요소가 보이고 RSS/Atom 루트가 없으면 HTML 로 본다.
  if (head.indexOf('<meta') !== -1 &&
      !/^<\?xml/.test(head) &&
      !/^<rss[\s>]/.test(head) &&
      !/^<feed[\s>]/.test(head)) {
    return 'html';
  }
  if (ct.indexOf('text/html') !== -1 && !/^<\?xml/.test(head)) return 'html';

  // JSON 오류 응답 (게이트웨이·API)
  if (head.charAt(0) === '{' || head.charAt(0) === '[') return 'json';

  // 정상 XML 후보
  if (/^<\?xml/.test(head)) return 'xml';
  if (/^<rss[\s>]/.test(head)) return 'xml';
  if (/^<feed[\s>]/.test(head)) return 'xml';
  if (ct.indexOf('xml') !== -1 || ct.indexOf('rss') !== -1 || ct.indexOf('atom') !== -1) return 'xml';

  // '<' 로 시작하는 미상 마크업은 XML 파서에 넘기지 않는다 (안전측)
  if (head.charAt(0) === '<') return 'unknown';
  return 'unknown';
}

/**
 * UrlFetchApp 응답 → {status, contentType, body}
 * Content-Type 의 charset 은 getContentText() 가 처리하므로 여기서는 표기만 남긴다.
 */
function hlf_readResponse_(resp) {
  var status = 0;
  var contentType = '';
  var body = '';
  try { status = Number(resp.getResponseCode()); } catch (e) { status = 0; }
  try {
    var headers = resp.getHeaders() || {};
    contentType = String(headers['Content-Type'] || headers['content-type'] || '');
  } catch (e2) { contentType = ''; }
  try { body = String(resp.getContentText() || ''); } catch (e3) { body = ''; }
  return { status: status, contentType: contentType, body: body };
}

/* ------------------------------------------------------------------ *
 * 2. 헤드라인 추출
 * ------------------------------------------------------------------ */

/** XML/HTML 엔티티·CDATA 해제 */
function hlf_decodeText_(value) {
  var s = String(value == null ? '' : value);
  s = s.replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1');
  s = s.replace(/&#x([0-9a-fA-F]+);/g, function (_m, hex) {
    return String.fromCharCode(parseInt(hex, 16));
  });
  s = s.replace(/&#([0-9]+);/g, function (_m, dec) {
    return String.fromCharCode(parseInt(dec, 10));
  });
  s = s.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
       .replace(/&quot;/g, '"').replace(/&apos;/g, "'")
       .replace(/&nbsp;/g, ' ');
  s = s.replace(/&amp;/g, '&');   // & 는 마지막
  s = s.replace(/<[^>]*>/g, '');  // 잔여 태그 제거
  return s.replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
}

/**
 * XmlService 로 파싱. 실패하면 null (호출부가 정규식 폴백으로 넘어간다).
 * Apps Script 실행 환경이 아닌 곳(Node 테스트)에서는 XmlService 가 없으므로 null.
 */
function hlf_parseWithXmlService_(xmlText, limit) {
  if (typeof XmlService === 'undefined') return null;
  try {
    var doc = XmlService.parse(xmlText);
    var root = doc.getRootElement();
    var items = [];
    var tags = ['item', 'entry'];
    for (var t = 0; t < tags.length; t++) {
      var found = root.getDescendants();
      // getDescendants() 는 Content[] 를 준다 — Element 만 추린다.
      for (var i = 0; i < found.length; i++) {
        var el = found[i];
        if (!el || typeof el.getName !== 'function') continue;
        if (String(el.getName()).toLowerCase() !== tags[t]) continue;
        var titleEl = el.getChild('title');
        if (!titleEl) continue;
        var title = hlf_decodeText_(titleEl.getText());
        if (title) items.push(title);
        if (items.length >= limit) return items;
      }
    }
    return items;
  } catch (e) {
    return null;
  }
}

/**
 * 정규식 기반 헤드라인 추출 (폴백).
 * XmlService 가 없거나 실패해도 <item>/<entry> 의 <title> 만 뽑는다.
 */
function hlf_extractTitles_(xmlText, limit) {
  var out = [];
  var seen = {};
  var text = String(xmlText || '');
  var blocks = text.match(/<(?:item|entry)\b[\s\S]*?<\/(?:item|entry)>/gi) || [];
  for (var i = 0; i < blocks.length; i++) {
    var m = blocks[i].match(/<title\b[^>]*>([\s\S]*?)<\/title>/i);
    if (!m) continue;
    var title = hlf_decodeText_(m[1]);
    if (!title || seen[title]) continue;
    seen[title] = true;
    out.push(title);
    if (out.length >= limit) break;
  }
  return out;
}

/* ------------------------------------------------------------------ *
 * 3. 피드 1건 수집
 * ------------------------------------------------------------------ */

function hlf_sleep_(ms) {
  if (!ms || ms <= 0) return;
  if (typeof Utilities !== 'undefined' && Utilities.sleep) {
    Utilities.sleep(ms);
    return;
  }
  var end = Date.now() + ms;
  while (Date.now() < end) { /* busy wait: 테스트/Node 전용 */ }
}

function hlf_defaultFetch_(url, opts) {
  return UrlFetchApp.fetch(url, {
    muteHttpExceptions: true,
    followRedirects: true,
    validateHttpsCertificates: true,
    headers: { 'User-Agent': opts.userAgent, 'Accept': 'application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.5' },
    timeoutSeconds: Math.max(1, Math.round(opts.timeoutMs / 1000))
  });
}

/**
 * 피드 1건을 가져와 헤드라인을 뽑는다. throw 하지 않는다.
 * @return {{url:string, ok:boolean, status:number, reason:string, titles:string[]}}
 */
function hlf_fetchFeed_(url, opts) {
  var o = {};
  for (var k in HLF_DEFAULTS) if (HLF_DEFAULTS.hasOwnProperty(k)) o[k] = HLF_DEFAULTS[k];
  if (opts) for (var k2 in opts) if (opts.hasOwnProperty(k2)) o[k2] = opts[k2];

  var fetchImpl = o.fetchImpl || hlf_defaultFetch_;
  var resp = null;
  var lastReason = 'network_error';

  for (var attempt = 1; attempt <= o.maxAttempts; attempt++) {
    try {
      resp = fetchImpl(url, o);
      var read = hlf_readResponse_(resp);
      if (read.status === 200) { resp = { __read: read }; break; }
      lastReason = 'http_' + read.status;
      // 4xx 는 재시도해도 같다 — 중단
      if (read.status >= 400 && read.status < 500) { resp = { __read: read }; break; }
      if (attempt < o.maxAttempts) hlf_sleep_(o.retryDelayMs * attempt);
    } catch (e) {
      resp = null;
      lastReason = 'network_error';
      if (attempt < o.maxAttempts) hlf_sleep_(o.retryDelayMs * attempt);
    }
  }

  if (!resp || !resp.__read) {
    return { url: url, ok: false, status: 0, reason: lastReason, titles: [] };
  }

  var r = resp.__read;
  var body = hlf_normalizeBody_(r.body);

  if (!body) {
    return { url: url, ok: false, status: r.status, reason: (r.status === 200 ? 'empty_body' : 'http_' + r.status), titles: [] };
  }

  var kind = hlf_sniff_(body, r.contentType);

  if (kind === 'html') {
    // ★ SAXParseException 의 직접 원인 차단 지점: HTML 은 파서에 넘기지 않는다.
    return { url: url, ok: false, status: r.status, reason: 'html_response_' + r.status, titles: [] };
  }
  if (kind === 'json') {
    return { url: url, ok: false, status: r.status, reason: 'json_response_' + r.status, titles: [] };
  }
  if (kind === 'empty') {
    return { url: url, ok: false, status: r.status, reason: 'empty_body', titles: [] };
  }
  if (r.status !== 200 && kind !== 'xml') {
    return { url: url, ok: false, status: r.status, reason: 'http_' + r.status, titles: [] };
  }

  var titles = null;
  if (kind === 'xml') {
    titles = hlf_parseWithXmlService_(body, o.limitPerFeed);
  }
  if (!titles || !titles.length) {
    titles = hlf_extractTitles_(body, o.limitPerFeed);
  }

  if (!titles.length) {
    // 2xx 가 아니면 상태코드를 사유로 남긴다 (본문이 XML 처럼 보여도).
    var emptyReason = (r.status === 200) ? 'no_items' : 'http_' + r.status;
    return { url: url, ok: false, status: r.status, reason: emptyReason, titles: [] };
  }

  return { url: url, ok: true, status: r.status, reason: 'ok', titles: titles };
}

/* ------------------------------------------------------------------ *
 * 4. 전체 수집
 * ------------------------------------------------------------------ */

/**
 * 여러 피드를 수집한다. 부분 실패 허용, 전부 실패 시 last-good 사용.
 *
 * @param {string[]} feeds   RSS/Atom URL 목록
 * @param {{get:function, set:function}} [cache]  없으면 캐시 미사용
 * @param {Object} [opts]    HLF_DEFAULTS 덮어쓰기
 * @return {{ok:boolean, headlines:string[], usedCache:boolean, reasonSummary:string, results:Object[]}}
 */
function collectHeadlines_(feeds, cache, opts) {
  var o = {};
  for (var k in HLF_DEFAULTS) if (HLF_DEFAULTS.hasOwnProperty(k)) o[k] = HLF_DEFAULTS[k];
  if (opts) for (var k2 in opts) if (opts.hasOwnProperty(k2)) o[k2] = opts[k2];

  var list = feeds || [];
  if (typeof list === 'string') list = [list];

  var results = [];
  var headlines = [];
  var seen = {};

  for (var i = 0; i < list.length; i++) {
    var res = hlf_fetchFeed_(list[i], o);
    results.push(res);
    if (!res.ok) continue;
    for (var j = 0; j < res.titles.length && headlines.length < o.limitTotal; j++) {
      if (seen[res.titles[j]]) continue;
      seen[res.titles[j]] = true;
      headlines.push(res.titles[j]);
    }
    if (headlines.length >= o.limitTotal) break;
  }

  if (headlines.length) {
    if (cache && cache.set) {
      try { cache.set(headlines); } catch (e) { /* 캐시 실패는 수집 결과를 막지 않는다 */ }
    }
    return { ok: true, headlines: headlines, usedCache: false, reasonSummary: '', results: results };
  }

  // 전부 실패 — 사유 요약
  var reasons = [];
  for (var r = 0; r < results.length; r++) {
    reasons.push((results[r].reason || 'unknown') + '@' + (r + 1));
  }
  var reasonSummary = reasons.length ? reasons.join(', ') : 'no_feed_configured';

  var cached = [];
  if (cache && cache.get) {
    try { cached = cache.get() || []; } catch (e2) { cached = []; }
  }

  return {
    ok: false,
    headlines: cached,
    usedCache: cached.length > 0,
    reasonSummary: reasonSummary,
    results: results
  };
}

/**
 * 결과 → Daily_Market_Raw 본문 줄
 * @return {string[]}
 */
function renderMarketContextLines_(result) {
  var r = result || { headlines: [], usedCache: false, reasonSummary: 'unknown' };
  var lines = [];
  var heads = r.headlines || [];

  if (heads.length) {
    if (r.usedCache) {
      lines.push('- (오늘 수집 실패: ' + (r.reasonSummary || 'unknown') + ' — 직전 성공 수집분으로 대체)');
    }
    for (var i = 0; i < heads.length; i++) {
      lines.push('- ' + heads[i]);
    }
    return lines;
  }

  lines.push('- 헤드라인 수집 실패: ' + (r.reasonSummary || 'unknown'));
  return lines;
}

/**
 * Apps Script 용 캐시 어댑터 (ScriptProperties).
 * 사용 예: collectHeadlines_(HLF_FEED_URLS, hlfCacheFromProperties_(), {})
 */
function hlfCacheFromProperties_() {
  var props = PropertiesService.getScriptProperties();
  return {
    get: function () {
      var raw = props.getProperty(HLF_CACHE_KEY);
      if (!raw) return [];
      try {
        var arr = JSON.parse(raw);
        return Object.prototype.toString.call(arr) === '[object Array]' ? arr : [];
      } catch (e) { return []; }
    },
    set: function (arr) {
      props.setProperty(HLF_CACHE_KEY, JSON.stringify(arr.slice(0, 20)));
    }
  };
}
