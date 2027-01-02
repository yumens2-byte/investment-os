"""feebiz/zernio_v2.py — Zernio API v2 클라이언트 (DN2027_0156, 공식 문서 2027-01-02 확인).

    업로드  POST /media/uploads → PUT uploadUrl → POST /media/uploads/{id}/complete
    검사    POST /posts/validations · 계정 상태 GET /account-health
    예약    POST /posts (Idempotency-Key 필수) — 자동 재시도 없음
    조회    GET /posts/{id} · GET /metrics/posts · 취소 DELETE /posts/{id}

예약 요청의 결과는 SCHEDULED / FAILED(명확한 4xx) / UNKNOWN(시간 초과·연결 끊김·5xx·해석 불가) 3가지다.
uploadUrl·키·계정 ID 는 로그에 남기지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from gen.nuna_weekly import secret_env

from . import config

VERSION = "1.1.0"
log = logging.getLogger("feebiz.zernio_v2")

CONTENT_TYPES = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".png": "image/png"}


# 요청이 접수되지 않았음이 분명한 409. 그 밖의 409 는 앞선 요청이 처리 중일 수 있어 UNKNOWN 으로 둔다.
DEFINITE_409 = frozenset({"duplicate_content", "account_parked", "account_reconnect_required", "reconnect_required",
                          "account_disconnected", "payment_method_required"})
_LOCAL_RUN = uuid.uuid4().hex               # Actions 밖에서는 프로세스마다 다른 값


class ZernioError(RuntimeError):
    """호출 실패(메시지는 마스킹됨)."""


class NotFound(ZernioError):
    """404 — 게시물이 없거나 이미 지워짐."""


class PlanError(ZernioError):
    """402 — 요금제·결제 문제. 즉시 중단한다."""


@dataclass(frozen=True)
class PostResult:
    status: str                 # SCHEDULED | FAILED | UNKNOWN
    post_id: str | None = None
    error: str | None = None


def _error(body: Any) -> str:
    e = body.get("error") if isinstance(body, dict) else None
    if isinstance(e, dict):
        return secret_env.redact(f"{e.get('code')}: {e.get('message')}", 200)
    return ""


class ZernioV2:
    def __init__(self, alias: str, session: Any = None, sleep: Callable[[float], None] = time.sleep) -> None:
        log.info("[feebiz:zernio_v2] v%s 시작 · key=%s", VERSION, alias)
        self._key = secret_env.require(config.ZERNIO_KEY_ENV[alias])
        if session is None:
            import requests

            session = requests.Session()
        self.s, self.alias, self._sleep = session, alias, sleep

    def _call(self, method: str, path: str, *, body: Any = None, params: Mapping[str, str] | None = None,
              idem: str | None = None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if idem:
            headers["Idempotency-Key"] = idem
        try:
            r = self.s.request(method, config.ZERNIO_BASE + path, params=params, headers=headers,
                               data=None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                               timeout=config.ZERNIO_TIMEOUT_SEC, allow_redirects=False)
        except Exception as e:
            raise ZernioError(f"{method} {path.split('/')[1]} 연결 실패: {type(e).__name__}") from None
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def _ok(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        status, body = self._call(method, path, **kw)
        name = path.split("/")[1]
        if status == 402:
            raise PlanError(f"{method} {name} HTTP 402 — Zernio 요금제·결제 확인 필요 ({_error(body)})")
        if not 200 <= status < 300 or not isinstance(body, dict):
            raise (NotFound if status == 404 else ZernioError)(f"{method} {name} HTTP {status} {_error(body)}")
        return body

    # ── 업로드 ──
    def _media_key(self, episode_id: str, sha: str) -> str:
        """키·회차·실행마다 다른 멱등키 — 다른 실행의 만료된 업로드 주소를 돌려받지 않게 한다."""
        run = (os.environ.get("GITHUB_RUN_ID") or _LOCAL_RUN, os.environ.get("GITHUB_RUN_ATTEMPT") or "0")
        return "feebiz-media-" + hashlib.sha256("|".join((self.alias, episode_id, *run, sha)).encode()).hexdigest()[:40]

    def upload(self, path: Path, episode_id: str) -> str:
        data = path.read_bytes()
        ctype = CONTENT_TYPES[path.suffix.lower()]
        sha = hashlib.sha256(data).hexdigest()
        up = self._ok("POST", "/media/uploads", body={"filename": path.name, "contentType": ctype, "size": len(data)},
                      idem=self._media_key(episode_id, sha))
        if not all(up.get(k) for k in ("id", "uploadUrl", "url")):
            raise ZernioError("업로드 응답에 id·uploadUrl·url 이 없음")
        secret_env.register(up["uploadUrl"])
        try:                                    # 저장소 직접 전송 — 인증 헤더를 보내지 않는다
            r = self.s.request("PUT", up["uploadUrl"], data=data, headers={"Content-Type": ctype}, timeout=300)
        except Exception as e:
            raise ZernioError(f"미디어 전송 실패: {type(e).__name__}") from None
        if not 200 <= r.status_code < 300:
            raise ZernioError(f"미디어 전송 HTTP {r.status_code}")
        done = self._ok("POST", f"/media/uploads/{quote(str(up['id']), safe='')}/complete")
        url = str(done.get("url") or up["url"])
        if not url.startswith("https://"):
            raise ZernioError("미디어 공개 URL 형식 오류")
        log.info("업로드 완료 %s %d바이트 sha256=%s", path.name, len(data), sha[:12])
        return url

    # ── 예약 ──
    def validate_post(self, body: Mapping[str, Any]) -> list[str]:
        """오류 목록(빈 목록 = 통과). 게시물을 만들지 않으므로 일시 오류는 다시 시도한다."""
        for i in range(config.VALIDATION_RETRIES + 1):
            if i:
                self._sleep(2.0 * i)
            try:
                status, res = self._call("POST", "/posts/validations", body=body)
            except ZernioError:
                if i == config.VALIDATION_RETRIES:
                    raise
                continue
            if status != 429 and status < 500:
                break
        if status != 200 or not isinstance(res, dict):
            raise ZernioError(f"POST posts 사전 검사 HTTP {status} {_error(res)}")
        issues = [i for i in res.get("issues") or [] if isinstance(i, dict) and i.get("severity") == "error"]
        out = [secret_env.redact(f"{i.get('code')}: {i.get('message')}", 200) for i in issues]
        return out if res.get("valid") is True else out or ["사전 검사 valid=false"]

    def schedule(self, body: Mapping[str, Any], idem: str) -> PostResult:
        """예약 1건. 어떤 경우에도 다시 보내지 않는다."""
        if body.get("publishNow") or not body.get("scheduledFor"):
            raise ZernioError("예약 시각 없는 요청은 보내지 않음")
        try:
            status, res = self._call("POST", "/posts", body=body, idem=idem)
        except ZernioError as e:
            return PostResult("UNKNOWN", error=str(e))
        post_id = str(res["id"]) if isinstance(res, dict) and res.get("id") else None
        if status == 201 and post_id:
            legs = [leg for leg in res.get("platforms") or [] if isinstance(leg, dict)]
            if res.get("status") == "failed" or any(leg.get("status") in ("failed", "cancelled") for leg in legs):
                return PostResult("FAILED", post_id, "HTTP 201 이지만 채널 상태가 실패")
            return PostResult("SCHEDULED", post_id)
        code = (res.get("error") or {}).get("code") if isinstance(res, dict) else None
        detail = f"HTTP {status} {_error(res)}".strip()
        if 400 <= status < 500 and status != 408 and (status != 409 or code in DEFINITE_409):
            return PostResult("FAILED", post_id, detail)
        return PostResult("UNKNOWN", post_id, detail)

    def cancel(self, post_id: str) -> None:
        """예약 취소. 이미 없으면(404) 취소된 것으로 본다."""
        status, body = self._call("DELETE", f"/posts/{quote(post_id, safe='')}")
        if status == 404 or (status == 200 and isinstance(body, dict) and body.get("deleted") is True):
            return
        raise ZernioError(f"예약 취소 실패 HTTP {status} {_error(body)}")

    def get_post(self, post_id: str) -> dict[str, Any]:
        return self._ok("GET", f"/posts/{quote(post_id, safe='')}")

    # ── 읽기 ──
    def health_status(self) -> int:
        """계정 상태 조회의 HTTP 상태만 돌려준다. 본문 형태는 미확인이라 해석·출력하지 않는다."""
        return self._call("GET", "/account-health")[0]

    def post_metrics(self, post_ids: Sequence[str]) -> Iterable[dict[str, Any]]:
        for i in range(0, len(post_ids), config.METRICS_BATCH):
            params = {"postId": ",".join(post_ids[i:i + config.METRICS_BATCH]), "granularity": "total",
                      "metrics": ",".join(config.METRIC_KEYS), "limit": "100"}
            for _ in range(20):
                res = self._ok("GET", "/metrics/posts", params=params)
                if not isinstance(res.get("data"), list):
                    raise ZernioError("성과 응답에 data 목록이 없음")
                yield from res["data"]
                missing = (res.get("meta") or {}).get("missingIds") or []
                if missing:
                    log.warning("성과 없음 %d건", len(missing))
                cursor = (res.get("pagination") or {}).get("nextCursor")
                if not cursor:
                    break
                params = params | {"cursor": cursor}
            else:
                raise ZernioError("성과 페이지가 너무 많음")
