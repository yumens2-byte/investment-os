-- ═════════════════════════════════════════════════════════════════════
-- X Engage DB 외부 트리거 (Supabase pg_cron → GitHub workflow_dispatch) — 2026-12-28
-- 대상: Supabase ccomoimhhttaklfadaos (pg_cron · pg_net · supabase_vault)
-- 선례: investment-os-kr docs/sql/dn2026_0105_kr_reply_dispatch.sql (같은 구조)
--
-- 왜: GitHub schedule 이벤트가 크게 밀린다. x_engage.yml 의 10분 publish 틱이
--     12/27~12/28 실측 4~7시간 간격으로만 발화 → 승인해도 마감(투표 23:20 KST·결과 12:00 KST)
--     전에 게시 단계가 돌지 못할 수 있다. pg_cron 은 분 단위로 정확하다.
-- 무엇: 정해진 시각에 x_engage.yml 을 workflow_dispatch(inputs.step=…, source=scheduler)로 호출한다.
--       게시 판정·승인 확인·선점(CAS)은 GitHub 실행이 그대로 한다 (이 함수는 '틱 공급원'일 뿐).
--       publish 는 대기열에 승인 대기·승인 건이 있을 때만 부른다 (빈 틱은 호출하지 않음).
-- 모드: private.x_engage_dispatch_config.mode = off | dry_run | live  (기본 dry_run = 호출 없이 기록만)
--       (이 모드는 '호출할지'만 정한다. X 게시 모드는 GitHub vars.X_ENGAGE_MODE 가 따로 정한다.)
-- 시크릿(Vault, 마스터가 등록):
--   github_x_engage_dispatch_pat — fine-grained PAT, 저장소 investment-os 한정, Actions: Read and write
--   ia_tg_bot_token / ia_tg_internal_chat_id — 호출 실패 묶음 경보 (이미 있음)
-- 멱등: 여러 번 실행해도 같은 결과 (IF NOT EXISTS / CREATE OR REPLACE / cron.schedule 이름 upsert)
-- 롤백: 파일 끝 [ROLLBACK] 블록
-- ═════════════════════════════════════════════════════════════════════

create schema if not exists private;

create table if not exists private.x_engage_dispatch_config (
    key        text primary key,
    value      text not null,
    updated_at timestamptz not null default now()
);
insert into private.x_engage_dispatch_config (key, value)
values ('mode', 'dry_run')
on conflict (key) do nothing;

create table if not exists private.x_engage_dispatch_log (
    id               bigserial primary key,
    requested_at     timestamptz not null default now(),
    step             text not null,
    mode             text not null,
    -- would_dispatch | requested | ok | failed | lost | error | no_secret
    status           text not null,
    request_id       bigint,
    http_status      integer,
    response_excerpt text,
    error            text,
    reconciled_at    timestamptz,
    notified_at      timestamptz
);
create index if not exists x_engage_dispatch_log_requested_at_idx
    on private.x_engage_dispatch_log (requested_at desc);
create index if not exists x_engage_dispatch_log_open_idx
    on private.x_engage_dispatch_log (status) where reconciled_at is null;

revoke all on private.x_engage_dispatch_config from public, anon, authenticated;
revoke all on private.x_engage_dispatch_log from public, anon, authenticated;


-- ── 틱: (publish 는 할 일 확인) → (모드별) GitHub 호출 ─────────────────
-- 반환값: off | bad_step | skipped_idle | skipped_recent | would_dispatch | requested | no_secret | error
create or replace function private.x_engage_dispatch(p_step text, p_now timestamptz default now())
returns text
language plpgsql
security definer
set search_path to ''
as $function$
declare
    v_mode text;
    v_pat  text;
    v_req  bigint;
begin
    if p_step not in ('gen_poll', 'gen_result', 'publish') then
        return 'bad_step';
    end if;

    select c.value into v_mode from private.x_engage_dispatch_config c where c.key = 'mode';
    v_mode := coalesce(lower(trim(v_mode)), 'dry_run');
    if v_mode not in ('off', 'dry_run', 'live') then
        v_mode := 'dry_run';                                  -- 오입력은 호출 없는 쪽으로
    end if;
    if v_mode = 'off' then
        return 'off';
    end if;

    if p_step = 'publish' then
        -- 승인 대기(만료 처리 포함)·승인 건이 없으면 부르지 않는다
        if not exists (
            select 1 from public.x_engage_queue q
             where q.status in ('awaiting_approval', 'approved')
        ) then
            return 'skipped_idle';
        end if;
        -- 직전 publish 호출 후 8분 이내면 생략 (큐 대기 중인 run 이 처리할 시간)
        if exists (
            select 1 from private.x_engage_dispatch_log l
             where l.step = 'publish'
               and l.status in ('would_dispatch', 'requested', 'ok')
               and l.requested_at > p_now - interval '8 minutes'
        ) then
            return 'skipped_recent';
        end if;
    end if;

    if v_mode = 'dry_run' then
        insert into private.x_engage_dispatch_log (requested_at, step, mode, status)
        values (p_now, p_step, v_mode, 'would_dispatch');
        return 'would_dispatch';
    end if;

    select ds.decrypted_secret into v_pat
      from vault.decrypted_secrets ds
     where ds.name = 'github_x_engage_dispatch_pat'
     limit 1;
    if v_pat is null or length(trim(v_pat)) = 0 then
        -- 시크릿 부재 기록은 1시간에 1건만 (10분 틱마다 쌓이지 않게)
        if not exists (
            select 1 from private.x_engage_dispatch_log l
             where l.status = 'no_secret' and l.requested_at > p_now - interval '1 hour'
        ) then
            insert into private.x_engage_dispatch_log (requested_at, step, mode, status, error)
            values (p_now, p_step, v_mode, 'no_secret', 'vault secret github_x_engage_dispatch_pat 없음');
        end if;
        return 'no_secret';
    end if;

    v_req := net.http_post(
        url := 'https://api.github.com/repos/yumens2-byte/investment-os/actions/workflows/x_engage.yml/dispatches',
        body := jsonb_build_object(
            'ref', 'main',
            'inputs', jsonb_build_object('step', p_step, 'mode', 'dry_run', 'source', 'scheduler')),
        headers := jsonb_build_object(
            'Authorization', 'Bearer ' || trim(v_pat),
            'Accept', 'application/vnd.github+json',
            'X-GitHub-Api-Version', '2022-11-28',
            'User-Agent', 'investment-os-x-engage-scheduler',
            'Content-Type', 'application/json'),
        timeout_milliseconds := 10000);

    insert into private.x_engage_dispatch_log (requested_at, step, mode, status, request_id)
    values (p_now, p_step, v_mode, 'requested', v_req);
    return 'requested';
exception when others then
    insert into private.x_engage_dispatch_log (requested_at, step, mode, status, error)
    values (p_now, coalesce(p_step, '?'), coalesce(v_mode, 'unknown'), 'error', left(sqlerrm, 300));
    return 'error';
end;
$function$;
-- 참고: inputs.mode='dry_run' 은 workflow_dispatch 필수 입력을 채우는 자리값이다.
--       source=scheduler 이면 워크플로가 이 값을 무시하고 vars.X_ENGAGE_MODE 를 쓴다.


-- ── 정산: 응답 반영 → 실패 묶음 경보 ────────────────────────────────
create or replace function private.x_engage_dispatch_reconcile()
returns integer
language plpgsql
security definer
set search_path to ''
as $function$
declare
    v_bot  text;
    v_chat text;
    v_fail integer;
    v_msg  text;
begin
    -- (a) 응답 정산: 2xx = ok, 그 외/timeout/오류 = failed
    update private.x_engage_dispatch_log l
       set http_status      = r.status_code,
           response_excerpt = left(coalesce(r.content, r.error_msg, ''), 300),
           status           = case
                                when r.status_code between 200 and 299
                                 and not coalesce(r.timed_out, false) then 'ok'
                                else 'failed'
                              end,
           error            = case when coalesce(r.timed_out, false) then 'timed_out'
                                   else left(r.error_msg, 300) end,
           reconciled_at    = now()
      from net._http_response r
     where r.id = l.request_id
       and l.reconciled_at is null
       and l.status = 'requested';

    -- (b) pg_net 응답 TTL(6시간) 경과 미정산 = lost
    update private.x_engage_dispatch_log
       set status = 'lost', reconciled_at = now()
     where status = 'requested'
       and reconciled_at is null
       and requested_at < now() - interval '6 hours';

    -- (c) 미통지 실패 묶음 경보
    select count(*) into v_fail
      from private.x_engage_dispatch_log
     where status in ('failed', 'lost', 'error', 'no_secret')
       and notified_at is null;
    if v_fail = 0 then
        return 0;
    end if;

    select ds.decrypted_secret into v_bot  from vault.decrypted_secrets ds
     where ds.name = 'ia_tg_bot_token' limit 1;
    select ds.decrypted_secret into v_chat from vault.decrypted_secrets ds
     where ds.name = 'ia_tg_internal_chat_id' limit 1;
    if v_bot is null or v_chat is null then
        return v_fail;                          -- 경보 수단 없음: 로그에만 남김
    end if;

    select '[x-engage-dispatch] 호출 실패 ' || count(*) || '건: '
           || string_agg(step || ' ' || status || coalesce('(' || http_status || ')', '')
                         || ' ' || to_char(requested_at at time zone 'UTC', 'MM-DD HH24:MI') || 'Z',
                         ', ' order by requested_at)
      into v_msg
      from private.x_engage_dispatch_log
     where status in ('failed', 'lost', 'error', 'no_secret')
       and notified_at is null;

    perform net.http_post(
        url := 'https://api.telegram.org/bot' || trim(v_bot) || '/sendMessage',
        body := jsonb_build_object('chat_id', trim(v_chat), 'text', left(v_msg, 3500)),
        timeout_milliseconds := 10000);

    update private.x_engage_dispatch_log
       set notified_at = now()
     where status in ('failed', 'lost', 'error', 'no_secret')
       and notified_at is null;
    return v_fail;
end;
$function$;

revoke all on function private.x_engage_dispatch(text, timestamptz) from public, anon, authenticated;
revoke all on function private.x_engage_dispatch_reconcile() from public, anon, authenticated;


-- ── 스케줄 (이름 upsert, 모두 UTC) ─────────────────────────────────
-- x_engage.yml 의 GitHub cron 과 같은 시각 (STD-SCHED-01 동시 갱신 대상)
--   gen_poll   : UTC 월~금 12:07 = KST 월~금 21:07
--   gen_result : UTC 월~금 22:37 = KST 화~토 07:37
--   publish    : UTC 0-14·22-23시 :02/:12/…/:52 = KST 07:02~23:52 (할 일 있을 때만 호출)
--   reconcile  : :09/:19/…/:59 (kr_reply_dispatch :04·:07, ia_* */10 과 분 단위로 비켜 둠)
select cron.schedule('x_engage_dispatch_gen_poll',   '7 12 * * 1-5',
                     $$select private.x_engage_dispatch('gen_poll')$$);
select cron.schedule('x_engage_dispatch_gen_result', '37 22 * * 1-5',
                     $$select private.x_engage_dispatch('gen_result')$$);
select cron.schedule('x_engage_dispatch_publish',    '2-59/10 0-14,22,23 * * *',
                     $$select private.x_engage_dispatch('publish')$$);
select cron.schedule('x_engage_dispatch_reconcile',  '9-59/10 * * * *',
                     $$select private.x_engage_dispatch_reconcile()$$);

notify pgrst, 'reload schema';


-- ── 단계 전환 (운영자 수동) ──────────────────────────────────────
-- P1 기록만:   update private.x_engage_dispatch_config set value='dry_run', updated_at=now() where key='mode';
-- P2 실호출:   update private.x_engage_dispatch_config set value='live',    updated_at=now() where key='mode';
-- 즉시 중지:   update private.x_engage_dispatch_config set value='off',     updated_at=now() where key='mode';
-- 점검:
--   select step, status, count(*), max(requested_at)
--     from private.x_engage_dispatch_log where requested_at > now() - interval '1 day' group by 1, 2;

-- [ROLLBACK]
-- select cron.unschedule('x_engage_dispatch_gen_poll');
-- select cron.unschedule('x_engage_dispatch_gen_result');
-- select cron.unschedule('x_engage_dispatch_publish');
-- select cron.unschedule('x_engage_dispatch_reconcile');
-- drop function if exists private.x_engage_dispatch(text, timestamptz);
-- drop function if exists private.x_engage_dispatch_reconcile();
-- drop table if exists private.x_engage_dispatch_log;
-- drop table if exists private.x_engage_dispatch_config;
