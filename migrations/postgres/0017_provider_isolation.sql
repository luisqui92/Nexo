-- Laboratory only. Stop workers before applying. No external network calls.
CREATE ROLE nexo_provider_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT USAGE ON SCHEMA nexo TO nexo_provider_worker;
ALTER TABLE nexo.ai_jobs ADD COLUMN mode text NOT NULL DEFAULT 'local_test' CHECK(mode IN ('local_test','provider')),
    ADD COLUMN provider text, ADD COLUMN model text,
    ADD CHECK ((mode='local_test' AND provider IS NULL AND model IS NULL)
        OR (mode='provider' AND provider IS NOT NULL AND model IS NOT NULL));
ALTER TABLE nexo.ai_jobs DROP CONSTRAINT ai_jobs_workspace_id_visit_id_visit_revision_key,
    ADD UNIQUE(workspace_id,visit_id,visit_revision,mode);
ALTER TABLE nexo.ai_attempts DROP CONSTRAINT ai_attempts_processor_check,
    ADD CHECK(processor IN ('local_test','provider'));

CREATE TABLE nexo.ai_provider_plans (
    workspace_id text PRIMARY KEY REFERENCES nexo.workspaces(id),
    enabled boolean NOT NULL DEFAULT false,
    provider text NOT NULL CHECK(provider IN ('openai')),
    model text NOT NULL CHECK(model ~ '^[A-Za-z0-9_.-]{1,100}$'),
    monthly_budget bigint NOT NULL CHECK(monthly_budget BETWEEN 0 AND 1000000000000),
    input_limit integer NOT NULL CHECK(input_limit BETWEEN 1 AND 100000),
    output_limit integer NOT NULL CHECK(output_limit BETWEEN 1 AND 100000),
    input_rate bigint NOT NULL CHECK(input_rate BETWEEN 0 AND 1000000000),
    output_rate bigint NOT NULL CHECK(output_rate BETWEEN 0 AND 1000000000),
    CHECK(input_rate+output_rate>0)
);
CREATE TABLE nexo.ai_provider_monthly (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    period date NOT NULL CHECK(EXTRACT(DAY FROM period)=1),
    reserved bigint NOT NULL DEFAULT 0 CHECK(reserved>=0),
    measured bigint NOT NULL DEFAULT 0 CHECK(measured>=0 AND measured<=reserved),
    PRIMARY KEY(workspace_id,period)
);
CREATE TABLE nexo.ai_provider_calls (
    job_id text PRIMARY KEY,
    attempt integer NOT NULL CHECK(attempt=1),
    workspace_id text NOT NULL,
    period date NOT NULL,
    provider text NOT NULL,
    model text NOT NULL,
    reserved bigint NOT NULL CHECK(reserved>0),
    input_limit integer NOT NULL,
    output_limit integer NOT NULL,
    input_rate bigint NOT NULL,
    output_rate bigint NOT NULL,
    input_tokens integer,
    output_tokens integer,
    measured bigint CHECK(measured BETWEEN 0 AND reserved),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    settled_at timestamptz,
    FOREIGN KEY(job_id,attempt) REFERENCES nexo.ai_attempts(job_id,attempt),
    FOREIGN KEY(workspace_id,job_id) REFERENCES nexo.ai_jobs(workspace_id,id),
    FOREIGN KEY(workspace_id,period) REFERENCES nexo.ai_provider_monthly(workspace_id,period),
    CHECK ((settled_at IS NULL AND measured IS NULL AND input_tokens IS NULL AND output_tokens IS NULL)
        OR (settled_at IS NOT NULL AND measured IS NOT NULL AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
            AND input_tokens BETWEEN 0 AND input_limit AND output_tokens BETWEEN 0 AND output_limit))
);
REVOKE ALL ON nexo.ai_provider_plans,nexo.ai_provider_monthly,nexo.ai_provider_calls FROM PUBLIC;

CREATE OR REPLACE FUNCTION nexo.claim_analysis()
RETURNS TABLE(job_id text,lease_token text,transcript text,attempt integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; source_text text; bucket date; chars integer; max_attempts bigint; max_chars bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j
        WHERE j.mode='local_test' AND ((j.status='queued' AND j.available_at<=clock_timestamp())
           OR (j.status='running' AND j.lease_until<=clock_timestamp()))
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




CREATE OR REPLACE FUNCTION nexo.finish_analysis(p_job text,p_lease text,p_result jsonb,p_error text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.mode='local_test' AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() THEN RETURN false; END IF;
    IF NOT nexo.ai_job_valid(job) THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',lease_token=NULL,lease_until=NULL,
            error_code='source_changed',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN false;
    END IF;
    IF p_error IS NULL THEN
        PERFORM nexo.validate_visit_sheet(p_result);
        IF octet_length(p_result::text)>16384 THEN RAISE EXCEPTION 'Result too large' USING ERRCODE='NX400'; END IF;
        UPDATE nexo.ai_jobs j SET status='succeeded',result=p_result,error_code=NULL,
            lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE j.id=job.id;
    ELSE
        IF p_result IS NOT NULL OR p_error NOT IN ('temporary','permanent')
        THEN RAISE EXCEPTION 'Invalid worker outcome' USING ERRCODE='NX400'; END IF;
        UPDATE nexo.ai_jobs j SET status=CASE WHEN p_error='temporary' AND j.attempts<3 THEN 'queued' ELSE 'failed' END,
            available_at=clock_timestamp()+make_interval(secs=>5*j.attempts),
            error_code=p_error,lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE j.id=job.id;
    END IF;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.finish_analysis(text,text,jsonb,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.finish_analysis(text,text,jsonb,text) TO nexo_ai_worker;

CREATE OR REPLACE FUNCTION nexo.enqueue_analysis(p_token_hash text,p_visit text,p_revision bigint)
RETURNS TABLE(job_id text,job_status text,created boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; visit nexo.records%ROWTYPE; job nexo.ai_jobs%ROWTYPE;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
    IF NOT EXISTS (SELECT 1 FROM nexo.workspaces w WHERE w.id=actor.workspace_id AND w.ai_enabled=1)
    THEN RAISE EXCEPTION 'AI disabled' USING ERRCODE='NX403'; END IF;
    -- Serialize only admission per tenant, not analysis or normal CRM requests.
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('ai-admission',actor.workspace_id)::text,0));
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=actor.workspace_id
        AND r.kind='visits' FOR SHARE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF visit.revision<>p_revision OR visit.body->>'status' IS DISTINCT FROM 'Borrador'
       OR NULLIF(visit.body->>'audioId','') IS NOT NULL OR NULLIF(visit.body->>'transcriptionJobId','') IS NOT NULL
    THEN RAISE EXCEPTION 'Revision or evidence conflict' USING ERRCODE='NX409'; END IF;
    IF NOT COALESCE(length(btrim(visit.body->>'transcript')) BETWEEN 15 AND 10000,false)
    THEN RAISE EXCEPTION 'Invalid transcript' USING ERRCODE='NX400'; END IF;
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.workspace_id=actor.workspace_id
        AND j.visit_id=p_visit AND j.visit_revision=p_revision AND j.mode='local_test';
    IF FOUND THEN RETURN QUERY SELECT job.id,job.status,false; RETURN; END IF;
    IF (SELECT count(*) FROM nexo.ai_jobs j WHERE j.workspace_id=actor.workspace_id AND j.status IN ('queued','running'))>=20
    THEN RAISE EXCEPTION 'Queue capacity' USING ERRCODE='NX429'; END IF;
    INSERT INTO nexo.ai_jobs(id,workspace_id,visit_id,visit_revision,actor_id,status)
        VALUES(gen_random_uuid()::text,actor.workspace_id,p_visit,p_revision,actor.user_id,'queued') RETURNING * INTO job;
    RETURN QUERY SELECT job.id,job.status,true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.enqueue_analysis(text,text,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.enqueue_analysis(text,text,bigint) TO nexo_client_writer;


CREATE OR REPLACE FUNCTION nexo.enqueue_provider_analysis(p_token_hash text,p_visit text,p_revision bigint)
RETURNS TABLE(job_id text,job_status text,created boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; visit nexo.records%ROWTYPE; job nexo.ai_jobs%ROWTYPE; plan nexo.ai_provider_plans%ROWTYPE;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
    IF NOT EXISTS (SELECT 1 FROM nexo.workspaces w WHERE w.id=actor.workspace_id AND w.ai_enabled=1)
    THEN RAISE EXCEPTION 'AI disabled' USING ERRCODE='NX403'; END IF;
    -- Serialize only admission per tenant, not analysis or normal CRM requests.
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('ai-admission',actor.workspace_id)::text,0));
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=actor.workspace_id
        AND r.kind='visits' FOR SHARE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF visit.revision<>p_revision OR visit.body->>'status' IS DISTINCT FROM 'Borrador'
       OR NULLIF(visit.body->>'audioId','') IS NOT NULL OR NULLIF(visit.body->>'transcriptionJobId','') IS NOT NULL
    THEN RAISE EXCEPTION 'Revision or evidence conflict' USING ERRCODE='NX409'; END IF;
    IF NOT COALESCE(length(btrim(visit.body->>'transcript')) BETWEEN 15 AND 10000,false)
    THEN RAISE EXCEPTION 'Invalid transcript' USING ERRCODE='NX400'; END IF;
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.workspace_id=actor.workspace_id
        AND j.visit_id=p_visit AND j.visit_revision=p_revision AND j.mode='provider';
    IF FOUND THEN RETURN QUERY SELECT job.id,job.status,false; RETURN; END IF;
    IF (SELECT count(*) FROM nexo.ai_jobs j WHERE j.workspace_id=actor.workspace_id AND j.status IN ('queued','running'))>=20
    THEN RAISE EXCEPTION 'Queue capacity' USING ERRCODE='NX429'; END IF;
    SELECT l.* INTO plan FROM nexo.ai_provider_plans l WHERE l.workspace_id=actor.workspace_id AND l.enabled FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Provider disabled' USING ERRCODE='NX403'; END IF;
    INSERT INTO nexo.ai_jobs(id,workspace_id,visit_id,visit_revision,actor_id,status,mode,provider,model)
        VALUES(gen_random_uuid()::text,actor.workspace_id,p_visit,p_revision,actor.user_id,'queued','provider',plan.provider,plan.model) RETURNING * INTO job;
    RETURN QUERY SELECT job.id,job.status,true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.enqueue_provider_analysis(text,text,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.enqueue_provider_analysis(text,text,bigint) TO nexo_client_writer;


DROP FUNCTION nexo.read_analysis(text,text,text);
CREATE FUNCTION nexo.read_analysis(p_token_hash text,p_visit text,p_job text)
RETURNS TABLE(job_id text,job_status text,attempts integer,source_revision bigint,stale boolean,result jsonb,error_code text,mode text,provider text,model text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; job nexo.ai_jobs%ROWTYPE; visit nexo.records%ROWTYPE; outdated boolean;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_visit AND r.kind='visits' AND r.workspace_id=actor.workspace_id;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.visit_id=p_visit AND j.workspace_id=actor.workspace_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    outdated:=NOT nexo.ai_job_valid(job);
    RETURN QUERY SELECT job.id,job.status,job.attempts,job.visit_revision,outdated,
        CASE WHEN outdated THEN NULL::jsonb ELSE job.result END,job.error_code,job.mode,job.provider,job.model;
END;
$$;
REVOKE ALL ON FUNCTION nexo.read_analysis(text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.read_analysis(text,text,text) TO nexo_client_writer;


CREATE OR REPLACE FUNCTION nexo.reserve_simulated_call(p_job text,p_lease text)
RETURNS TABLE(input_limit integer,output_limit integer,reserved bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; plan nexo.ai_simulated_plans%ROWTYPE; bucket date; amount bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.mode='local_test' AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() OR NOT nexo.ai_job_valid(job) THEN RETURN; END IF;
    IF EXISTS(SELECT 1 FROM nexo.ai_simulated_calls c WHERE c.job_id=job.id AND c.attempt=job.attempts)
    THEN RETURN; END IF;
    IF NOT EXISTS(SELECT 1 FROM nexo.ai_attempts a WHERE a.job_id=job.id AND a.attempt=job.attempts AND a.outcome='claimed')
    THEN RETURN; END IF;
    SELECT l.* INTO plan FROM nexo.ai_simulated_plans l WHERE l.workspace_id=job.workspace_id FOR SHARE;
    IF NOT FOUND THEN RETURN; END IF;
    amount:=nexo.simulated_cost(plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    IF amount<=0 OR amount>plan.monthly_budget THEN RETURN; END IF;
    bucket:=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    INSERT INTO nexo.ai_simulated_monthly(workspace_id,period) VALUES(job.workspace_id,bucket)
        ON CONFLICT(workspace_id,period) DO NOTHING;
    UPDATE nexo.ai_simulated_monthly m SET reserved=m.reserved+amount
        WHERE m.workspace_id=job.workspace_id AND m.period=bucket
          AND m.reserved+amount<=plan.monthly_budget;
    IF NOT FOUND THEN RETURN; END IF;
    INSERT INTO nexo.ai_simulated_calls(job_id,attempt,workspace_id,period,reserved,input_limit,output_limit,input_rate,output_rate)
        VALUES(job.id,job.attempts,job.workspace_id,bucket,amount,plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    RETURN QUERY SELECT plan.input_limit,plan.output_limit,amount;
END;
$$;
REVOKE ALL ON FUNCTION nexo.reserve_simulated_call(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.reserve_simulated_call(text,text) TO nexo_ai_worker;


CREATE OR REPLACE FUNCTION nexo.settle_simulated_call(p_job text,p_lease text,p_input integer,p_output integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; call_row nexo.ai_simulated_calls%ROWTYPE; amount bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.mode='local_test' AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() THEN RETURN false; END IF;
    SELECT c.* INTO call_row FROM nexo.ai_simulated_calls c WHERE c.job_id=job.id AND c.attempt=job.attempts FOR UPDATE;
    IF NOT FOUND OR call_row.settled_at IS NOT NULL THEN RETURN false; END IF;
    IF p_input IS NULL OR p_output IS NULL OR p_input<0 OR p_output<0
        OR p_input>call_row.input_limit OR p_output>call_row.output_limit
    THEN RAISE EXCEPTION 'Invalid simulated usage' USING ERRCODE='NX400'; END IF;
    amount:=nexo.simulated_cost(p_input,p_output,call_row.input_rate,call_row.output_rate);
    UPDATE nexo.ai_simulated_calls c SET input_tokens=p_input,output_tokens=p_output,
        measured=amount,settled_at=clock_timestamp() WHERE c.job_id=job.id AND c.attempt=job.attempts;
    UPDATE nexo.ai_simulated_monthly m SET measured=m.measured+amount
        WHERE m.workspace_id=job.workspace_id AND m.period=call_row.period;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.settle_simulated_call(text,text,integer,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.settle_simulated_call(text,text,integer,integer) TO nexo_ai_worker;


CREATE FUNCTION nexo.claim_provider_analysis()
RETURNS TABLE(job_id text,lease_token text,transcript text,provider text,model text,input_limit integer,output_limit integer,reserved bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; plan nexo.ai_provider_plans%ROWTYPE;
    source_text text; bucket date; chars integer; amount bigint;
    max_attempts bigint; max_chars bigint; consumed nexo.ai_monthly_usage%ROWTYPE;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.mode='provider'
        AND ((j.status='queued' AND j.available_at<=clock_timestamp()) OR (j.status='running' AND j.lease_until<=clock_timestamp()))
        ORDER BY CASE WHEN j.status='queued' THEN j.available_at ELSE j.lease_until END,j.id
        LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    IF job.status='running' OR job.attempts<>0 THEN
        UPDATE nexo.ai_jobs j SET status='failed',lease_token=NULL,lease_until=NULL,error_code='provider_outcome_unknown',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    IF NOT nexo.ai_job_valid(job) THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',error_code='source_changed',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    SELECT l.* INTO plan FROM nexo.ai_provider_plans l WHERE l.workspace_id=job.workspace_id
        AND l.enabled AND l.provider=job.provider AND l.model=job.model FOR SHARE;
    IF NOT FOUND THEN
        UPDATE nexo.ai_jobs j SET status='failed',error_code='provider_disabled',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    SELECT r.body->>'transcript' INTO source_text FROM nexo.records r WHERE r.id=job.visit_id
        AND r.workspace_id=job.workspace_id AND r.revision=job.visit_revision;
    IF NOT FOUND THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',error_code='source_changed',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    chars:=length(source_text);
    bucket:=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    amount:=nexo.simulated_cost(plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    SELECT l.monthly_attempts,l.monthly_characters INTO max_attempts,max_chars FROM nexo.ai_usage_limits l
        WHERE l.workspace_id=job.workspace_id FOR SHARE;
    IF NOT FOUND THEN max_attempts:=100; max_chars:=1000000; END IF;
    INSERT INTO nexo.ai_monthly_usage(workspace_id,period) VALUES(job.workspace_id,bucket) ON CONFLICT DO NOTHING;
    SELECT u.* INTO consumed FROM nexo.ai_monthly_usage u WHERE u.workspace_id=job.workspace_id AND u.period=bucket FOR UPDATE;
    IF consumed.attempts>=max_attempts OR consumed.characters+chars>max_chars THEN
        UPDATE nexo.ai_jobs j SET status='failed',error_code='quota_exhausted',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    INSERT INTO nexo.ai_provider_monthly(workspace_id,period) VALUES(job.workspace_id,bucket) ON CONFLICT DO NOTHING;
    UPDATE nexo.ai_provider_monthly m SET reserved=m.reserved+amount WHERE m.workspace_id=job.workspace_id
        AND m.period=bucket AND amount>0 AND m.reserved+amount<=plan.monthly_budget;
    IF NOT FOUND THEN
        UPDATE nexo.ai_jobs j SET status='failed',error_code='budget_exhausted',updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN;
    END IF;
    UPDATE nexo.ai_monthly_usage u SET attempts=u.attempts+1,characters=u.characters+chars
        WHERE u.workspace_id=job.workspace_id AND u.period=bucket;
    UPDATE nexo.ai_jobs j SET status='running',attempts=1,lease_token=gen_random_uuid()::text,
        lease_until=clock_timestamp()+interval '90 seconds',updated_at=clock_timestamp() WHERE j.id=job.id RETURNING * INTO job;
    INSERT INTO nexo.ai_attempts(job_id,attempt,workspace_id,period,characters,processor,outcome)
        VALUES(job.id,1,job.workspace_id,bucket,chars,'provider','claimed');
    INSERT INTO nexo.ai_provider_calls(job_id,attempt,workspace_id,period,provider,model,reserved,input_limit,output_limit,input_rate,output_rate)
        VALUES(job.id,1,job.workspace_id,bucket,job.provider,job.model,amount,plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    RETURN QUERY SELECT job.id,job.lease_token,source_text,job.provider,job.model,plan.input_limit,plan.output_limit,amount;
END;
$$;
REVOKE ALL ON FUNCTION nexo.claim_provider_analysis() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.claim_provider_analysis() TO nexo_provider_worker;

CREATE FUNCTION nexo.finish_provider_analysis(p_job text,p_lease text,p_result jsonb,p_input integer,p_output integer,p_error boolean)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; call_row nexo.ai_provider_calls%ROWTYPE; amount bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.mode='provider' AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() THEN RETURN false; END IF;
    SELECT c.* INTO call_row FROM nexo.ai_provider_calls c WHERE c.job_id=job.id FOR UPDATE;
    IF NOT FOUND OR call_row.settled_at IS NOT NULL THEN RETURN false; END IF;
    IF p_error IS NULL OR (p_error AND p_result IS NOT NULL)
        OR (NOT p_error AND (p_input IS NULL OR p_output IS NULL))
        OR ((p_input IS NULL)<>(p_output IS NULL))
    THEN RAISE EXCEPTION 'Invalid provider outcome' USING ERRCODE='NX400'; END IF;
    IF NOT p_error THEN
        PERFORM nexo.validate_visit_sheet(p_result);
        IF octet_length(p_result::text)>16384 THEN RAISE EXCEPTION 'Result too large' USING ERRCODE='NX400'; END IF;
    END IF;
    IF p_input IS NOT NULL THEN
        IF p_input<0 OR p_output<0 OR p_input>call_row.input_limit OR p_output>call_row.output_limit
        THEN RAISE EXCEPTION 'Provider usage outside reservation' USING ERRCODE='NX400'; END IF;
        amount:=nexo.simulated_cost(p_input,p_output,call_row.input_rate,call_row.output_rate);
        UPDATE nexo.ai_provider_calls c SET input_tokens=p_input,output_tokens=p_output,measured=amount,
            settled_at=clock_timestamp() WHERE c.job_id=job.id;
        UPDATE nexo.ai_provider_monthly m SET measured=m.measured+amount
            WHERE m.workspace_id=job.workspace_id AND m.period=call_row.period;
    END IF;
    IF NOT nexo.ai_job_valid(job) OR NOT EXISTS(SELECT 1 FROM nexo.ai_provider_plans l
        WHERE l.workspace_id=job.workspace_id AND l.enabled AND l.provider=job.provider AND l.model=job.model) THEN
        UPDATE nexo.ai_jobs j SET status='cancelled',error_code='source_changed',lease_token=NULL,lease_until=NULL,
            updated_at=clock_timestamp() WHERE j.id=job.id;
        RETURN false;
    END IF;
    UPDATE nexo.ai_jobs j SET status=CASE WHEN p_error THEN 'failed' ELSE 'succeeded' END,
        result=CASE WHEN p_error THEN NULL ELSE p_result END,
        error_code=CASE WHEN p_error THEN 'provider_outcome_unknown' ELSE NULL END,
        lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE j.id=job.id;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.finish_provider_analysis(text,text,jsonb,integer,integer,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.finish_provider_analysis(text,text,jsonb,integer,integer,boolean) TO nexo_provider_worker;
