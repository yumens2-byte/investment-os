-- feebiz_001_tables (DN2027_0156, v1.1.0) — 작성만 함. 회장의 "운영반영" 지시 뒤에 1회 적용한다.
-- 접근: GitHub Actions 는 service_role, 예약 작업은 Supabase 연결로 feebiz_copies 에 추가만 한다.
BEGIN;

CREATE TABLE public.feebiz_episodes (
  episode_id      TEXT PRIMARY KEY CHECK (episode_id ~ '^feebiz-[0-9]{8}-(fx_flip|lev_gap|ant_talk)$'),
  week_start      DATE NOT NULL CHECK (EXTRACT(ISODOW FROM week_start) = 1),
  publish_date    DATE NOT NULL,
  topic           TEXT NOT NULL CHECK (topic IN ('fx_flip','lev_gap','ant_talk')),
  mode            TEXT NOT NULL CHECK (mode IN ('shadow','live')),
  status          TEXT NOT NULL DEFAULT 'PLANNED' CHECK (status IN (
                    'PLANNED','FACTS_OK','COPY_OK','RENDERED','STAGED','APPROVED','SCHEDULED','PUBLISHED',
                    'SKIPPED','NO_COPY','EXPIRED','CANCELLED','PARTIAL','FAILED','UNKNOWN')),
  facts_json      JSONB,
  media_json      JSONB,
  scheduled_for   TIMESTAMPTZ NOT NULL,
  approved_at     TIMESTAMPTZ,
  approved_by     TEXT,
  approved_run_id TEXT,
  rechecked_at    TIMESTAMPTZ,
  last_error      TEXT,
  version         TEXT NOT NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (publish_date, topic)
);
CREATE INDEX idx_feebiz_episodes_week ON public.feebiz_episodes (week_start);
CREATE INDEX idx_feebiz_episodes_sched ON public.feebiz_episodes (scheduled_for);

CREATE TABLE public.feebiz_copies (
  id           BIGSERIAL PRIMARY KEY,
  episode_id   TEXT NOT NULL UNIQUE REFERENCES public.feebiz_episodes(episode_id),
  copy_json    JSONB NOT NULL CHECK (jsonb_typeof(copy_json) = 'object'),
  copy_sha256  TEXT NOT NULL CHECK (copy_sha256 ~ '^[0-9a-f]{64}$'),
  task_version TEXT NOT NULL,
  repo_sha     TEXT NOT NULL CHECK (repo_sha ~ '^[0-9a-f]{7,40}$'),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE public.feebiz_targets (
  id              BIGSERIAL PRIMARY KEY,
  episode_id      TEXT NOT NULL REFERENCES public.feebiz_episodes(episode_id),
  platform        TEXT NOT NULL CHECK (platform IN ('youtube','instagram','facebook','threads')),
  status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
                    'PENDING','REQUESTING','SCHEDULED','PUBLISHED','FAILED','UNKNOWN','EXPIRED','CANCELLED')),
  idempotency_key TEXT NOT NULL UNIQUE,
  post_id         TEXT,
  post_url        TEXT,
  topic_tag       TEXT,
  published_at    TIMESTAMPTZ,
  last_error      TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (episode_id, platform)
);

CREATE TABLE public.feebiz_costs (
  id         BIGSERIAL PRIMARY KEY,
  episode_id TEXT NOT NULL REFERENCES public.feebiz_episodes(episode_id),
  step       TEXT NOT NULL CHECK (step IN ('tts')),
  model      TEXT NOT NULL,
  units      NUMERIC(12,3) NOT NULL CHECK (units >= 0),
  usd        NUMERIC(12,6) NOT NULL CHECK (usd >= 0),
  fx_rate    NUMERIC(10,2) NOT NULL CHECK (fx_rate > 0),
  krw        NUMERIC(10,2) NOT NULL CHECK (krw >= 0),
  state      TEXT NOT NULL CHECK (state IN ('reserved','charged')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_feebiz_costs_created ON public.feebiz_costs (created_at);
CREATE INDEX idx_feebiz_costs_episode ON public.feebiz_costs (episode_id);

CREATE TABLE public.feebiz_metrics (
  id           BIGSERIAL PRIMARY KEY,
  source       TEXT NOT NULL CHECK (source IN ('feebiz','nuna')),
  platform     TEXT NOT NULL CHECK (platform IN ('youtube','instagram','facebook','threads')),
  post_id      TEXT NOT NULL,
  checkpoint_h INT NOT NULL CHECK (checkpoint_h IN (0,24,72,168)),
  views        BIGINT,
  reach        BIGINT,
  likes        BIGINT,
  comments     BIGINT,
  shares       BIGINT,
  saves        BIGINT,
  published_at TIMESTAMPTZ,
  collected_at TIMESTAMPTZ NOT NULL,
  UNIQUE (source, platform, post_id, checkpoint_h)
);
COMMENT ON COLUMN public.feebiz_metrics.checkpoint_h IS '발행 후 시간. 0 = 시점을 지정하지 않은 조회 시점 누적값(NUNA 기준선)';
COMMENT ON COLUMN public.feebiz_metrics.views IS 'NULL = 플랫폼이 주지 않음(0 과 다름)';

ALTER TABLE public.feebiz_episodes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feebiz_copies   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feebiz_targets  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feebiz_costs    ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feebiz_metrics  ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.feebiz_episodes, public.feebiz_copies, public.feebiz_targets, public.feebiz_costs,
  public.feebiz_metrics FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON SEQUENCE public.feebiz_copies_id_seq, public.feebiz_targets_id_seq, public.feebiz_costs_id_seq,
  public.feebiz_metrics_id_seq FROM PUBLIC, anon, authenticated, service_role;
-- GitHub 는 원고를 읽기만 한다. 삭제 권한은 어느 테이블에도 주지 않는다.
GRANT SELECT ON public.feebiz_copies TO service_role;
GRANT SELECT, INSERT, UPDATE ON public.feebiz_episodes, public.feebiz_targets, public.feebiz_costs,
  public.feebiz_metrics TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.feebiz_targets_id_seq, public.feebiz_costs_id_seq,
  public.feebiz_metrics_id_seq TO service_role;

COMMENT ON COLUMN public.feebiz_episodes.rechecked_at IS '최신 종가로 재확인을 마친 시각(guard 또는 발행 승인 직전)';

NOTIFY pgrst, 'reload schema';
COMMIT;
