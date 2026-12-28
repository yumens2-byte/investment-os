-- ============================================================
-- X Engage 승인 대기열 (예측 투표 + 결과 답글) — 2026-12-22
-- 적용: 마스터가 Supabase(ccomoimhhttaklfadaos) SQL Editor에서 실행. 여러 번 실행해도 안전(멱등, STD-DB-02).
-- 권한(2026-12-28 운영 보완): 서버 전용 키(service_role)만 읽고 쓴다. 공개 키(anon·authenticated)는 권한 없음.
--   이유: 이 표의 status='approved' 행은 live 모드에서 X 게시로 이어진다. 공개 키로 쓸 수 있으면
--   승인 없이 게시를 일으킬 수 있다. 그래서 STD-DB-03(RLS 비활성 + anon 권한)의 예외로 둔다.
--   service_role 은 RLS 를 우회하므로 정책은 두지 않는다(= 공개 키는 RLS 로도 막힘).
--   이미 v0.1.0 으로 만든 DB 도 이 파일을 다시 실행하면 잠긴다.
--   순서: 워크플로가 SUPABASE_SERVICE_ROLE_KEY 를 쓰는 버전(PR 머지) → 이 파일 실행.
--   거꾸로 실행해도 안전하다(공개 키 실행은 권한 오류로 멈출 뿐 게시하지 않음).
-- 적용 후: NOTIFY pgrst, 'reload schema';
-- ============================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.x_engage_queue (
    id                    BIGSERIAL PRIMARY KEY,
    item_type             TEXT NOT NULL CHECK (item_type IN ('poll', 'poll_result')),
    session_date          DATE NOT NULL,                 -- 미국 동부 기준 정규장 세션 날짜
    status                TEXT NOT NULL DEFAULT 'awaiting_approval'
                          CHECK (status IN ('awaiting_approval', 'approved', 'held', 'posting',
                                            'posted', 'shadow_done', 'failed', 'expired')),
    mode                  TEXT NOT NULL CHECK (mode IN ('shadow', 'live')),
    body                  TEXT NOT NULL,
    poll_options          JSONB,                         -- ["황소 🐂 (상승)", "곰 🐻 (하락)"]
    outcome               TEXT CHECK (outcome IN ('bull', 'bear', 'flat')),
    reply_to_queue_id     BIGINT REFERENCES public.x_engage_queue(id),
    reply_to_post_id      TEXT,
    payload               JSONB,                         -- 지수 등락률·연승·득표
    text_hash             TEXT NOT NULL,
    tg_message_id         TEXT,
    approval_expires_at   TIMESTAMPTZ NOT NULL,
    decided_at            TIMESTAMPTZ,
    decided_by            TEXT,
    x_post_id             TEXT,
    posted_at             TIMESTAMPTZ,
    viral_log_id          UUID,
    error                 TEXT,
    policy_version        TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (item_type, session_date),
    UNIQUE (text_hash)
);

CREATE INDEX IF NOT EXISTS idx_x_engage_queue_status ON public.x_engage_queue(status);

ALTER TABLE public.x_engage_queue ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.x_engage_queue FROM PUBLIC, anon, authenticated;
REVOKE ALL ON SEQUENCE public.x_engage_queue_id_seq FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.x_engage_queue TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.x_engage_queue_id_seq TO service_role;

COMMIT;

NOTIFY pgrst, 'reload schema';
