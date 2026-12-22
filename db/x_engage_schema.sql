-- ============================================================
-- X Engage 승인 대기열 (예측 투표 + 결과 답글) — 2026-12-22
-- 적용: 마스터가 Supabase(ccomoimhhttaklfadaos) SQL Editor에서 실행. 여러 번 실행해도 안전(멱등, STD-DB-02).
-- 권한: kr_sleeve_* 와 같은 패턴(RLS 비활성 + anon 권한, STD-DB-03).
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

ALTER TABLE public.x_engage_queue DISABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON public.x_engage_queue TO anon, service_role;
GRANT USAGE, SELECT ON SEQUENCE public.x_engage_queue_id_seq TO anon, service_role;

COMMIT;

NOTIFY pgrst, 'reload schema';
