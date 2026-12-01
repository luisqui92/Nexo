-- Laboratory only. Apply with workers stopped, after 0014.
-- Counts reserved processing attempts and input characters, NOT tokens or money.
CREATE TABLE nexo.ai_usage_limits (
    workspace_id text PRIMARY KEY REFERENCES nexo.workspaces(id),
    monthly_attempts bigint NOT NULL CHECK(monthly_attempts BETWEEN 0 AND 1000000),
    monthly_characters bigint NOT NULL CHECK(monthly_characters BETWEEN 0 AND 10000000000)
);
CREATE TABLE nexo.ai_monthly_usage (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    period date NOT NULL CHECK(EXTRACT(DAY FROM period)=1),
    attempts bigint NOT NULL DEFAULT 0 CHECK(attempts>=0),
    characters bigint NOT NULL DEFAULT 0 CHECK(characters>=0),
    PRIMARY KEY(workspace_id,period)
);
ALTER TABLE nexo.ai_jobs ADD CONSTRAINT ai_jobs_workspace_id_unique UNIQUE(workspace_id,id);
CREATE TABLE nexo.ai_attempts (
    job_id text NOT NULL,
    attempt integer NOT NULL CHECK(attempt BETWEEN 1 AND 3),
    workspace_id text NOT NULL,
    period date NOT NULL,
    characters integer NOT NULL CHECK(characters BETWEEN 15 AND 10000),
    processor text NOT NULL CHECK(processor='local_test'),
    outcome text NOT NULL CHECK(outcome IN ('claimed','succeeded','retry','failed','cancelled','expired')),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended_at timestamptz,
    PRIMARY KEY(job_id,attempt),
    FOREIGN KEY(workspace_id,job_id) REFERENCES nexo.ai_jobs(workspace_id,id),
    FOREIGN KEY(workspace_id,period) REFERENCES nexo.ai_monthly_usage(workspace_id,period)
);
REVOKE ALL ON nexo.ai_usage_limits,nexo.ai_monthly_usage,nexo.ai_attempts FROM PUBLIC;

CREATE FUNCTION nexo.record_analysis_outcome() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF OLD.status='running' AND (NEW.status<>'running' OR NEW.attempts<>OLD.attempts) THEN
        UPDATE nexo.ai_attempts a SET outcome=CASE
            WHEN NEW.attempts<>OLD.attempts OR OLD.lease_until<=clock_timestamp() THEN 'expired'
            WHEN NEW.status='queued' THEN 'retry'
            ELSE NEW.status END, ended_at=clock_timestamp()
        WHERE a.job_id=OLD.id AND a.attempt=OLD.attempts AND a.workspace_id=OLD.workspace_id AND a.outcome='claimed';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.record_analysis_outcome() FROM PUBLIC;
CREATE TRIGGER record_analysis_outcome AFTER UPDATE ON nexo.ai_jobs
FOR EACH ROW EXECUTE FUNCTION nexo.record_analysis_outcome();

CREATE OR REPLACE FUNCTION nexo.claim_analysis()
RETURNS TABLE(job_id text,lease_token text,transcript text,attempt integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; source_text text; bucket date; chars integer; max_attempts bigint; max_chars bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j
        WHERE (j.status='queued' AND j.available_at<=clock_timestamp())
           OR (j.status='running' AND j.lease_until<=clock_timestamp())
        ORDER BY CASE WHEN j.status='queued' THEN j.available_at ELSE j.lease_until END,j.id
        LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    IF NOT nexo.ai_job_valid(job) THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',lease_token=NULL,lease_until=NULL,
            error_code='source_changed',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    IF job.attempts>=3 THEN
        UPDATE nexo.ai_jobs j SET status='failed',lease_token=NULL,lease_until=NULL,
            error_code='attempts_exhausted',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    SELECT r.body->>'transcript' INTO source_text FROM nexo.records r WHERE r.id=job.visit_id
        AND r.workspace_id=job.workspace_id AND r.revision=job.visit_revision;
    IF NOT FOUND THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',lease_token=NULL,lease_until=NULL,
            error_code='source_changed',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    -- Reserve capacity before releasing the transcript. All workers share
    -- this tenant/month counter. Failed or abandoned attempts are not refunded.
    bucket := (date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    chars := length(source_text);
    SELECT l.monthly_attempts,l.monthly_characters INTO max_attempts,max_chars
        FROM nexo.ai_usage_limits l WHERE l.workspace_id=job.workspace_id FOR SHARE;
    IF NOT FOUND THEN max_attempts:=100; max_chars:=1000000; END IF;
    INSERT INTO nexo.ai_monthly_usage(workspace_id,period) VALUES(job.workspace_id,bucket)
        ON CONFLICT(workspace_id,period) DO NOTHING;
    UPDATE nexo.ai_monthly_usage u SET attempts=u.attempts+1,characters=u.characters+chars
        WHERE u.workspace_id=job.workspace_id AND u.period=bucket
          AND u.attempts<max_attempts AND u.characters+chars<=max_chars;
    IF NOT FOUND THEN
        UPDATE nexo.ai_jobs j SET status='failed',lease_token=NULL,lease_until=NULL,
            error_code='quota_exhausted',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    UPDATE nexo.ai_jobs j SET status='running',attempts=j.attempts+1,
        lease_token=gen_random_uuid()::text,lease_until=clock_timestamp()+interval '90 seconds',
        error_code=NULL,updated_at=clock_timestamp() WHERE j.id=job.id RETURNING * INTO job;
    INSERT INTO nexo.ai_attempts(job_id,attempt,workspace_id,period,characters,processor,outcome)
        VALUES(job.id,job.attempts,job.workspace_id,bucket,chars,'local_test','claimed');
    RETURN QUERY SELECT job.id,job.lease_token,source_text,job.attempts;
END;
$$;
REVOKE ALL ON FUNCTION nexo.claim_analysis() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.claim_analysis() TO nexo_ai_worker;



CREATE FUNCTION nexo.read_ai_usage(p_token_hash text)
RETURNS TABLE(period date,attempts bigint,characters bigint,attempt_limit bigint,character_limit bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; bucket date;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF actor.user_role<>'admin' AND NOT EXISTS(
        SELECT 1 FROM nexo.users u WHERE u.id=actor.user_id AND u.workspace_id=actor.workspace_id AND u.workspace_kind='independent')
    THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
    bucket:=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    RETURN QUERY SELECT bucket,COALESCE(u.attempts,0::bigint),COALESCE(u.characters,0::bigint),
        COALESCE(l.monthly_attempts,100::bigint),COALESCE(l.monthly_characters,1000000::bigint)
    FROM nexo.workspaces w LEFT JOIN nexo.ai_monthly_usage u ON u.workspace_id=w.id AND u.period=bucket
        LEFT JOIN nexo.ai_usage_limits l ON l.workspace_id=w.id WHERE w.id=actor.workspace_id;
END;
$$;
REVOKE ALL ON FUNCTION nexo.read_ai_usage(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.read_ai_usage(text) TO nexo_client_writer;
