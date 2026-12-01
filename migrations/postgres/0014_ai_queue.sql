-- Laboratory only. No external AI calls; queue and worker privilege boundary.
CREATE ROLE nexo_ai_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT USAGE ON SCHEMA nexo TO nexo_ai_worker;

CREATE TABLE nexo.ai_jobs (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    visit_id text NOT NULL,
    visit_revision bigint NOT NULL CHECK (visit_revision>0),
    actor_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_until timestamptz,
    lease_token text,
    result jsonb,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(workspace_id,visit_id,visit_revision),
    FOREIGN KEY(workspace_id,visit_id) REFERENCES nexo.records(workspace_id,id),
    FOREIGN KEY(workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id),
    CHECK ((status='running')=(lease_until IS NOT NULL AND lease_token IS NOT NULL)),
    CHECK ((status='succeeded')=(result IS NOT NULL))
);
CREATE INDEX ai_jobs_ready ON nexo.ai_jobs(available_at,id) WHERE status='queued';
CREATE INDEX ai_jobs_expired ON nexo.ai_jobs(lease_until,id) WHERE status='running';
CREATE INDEX ai_jobs_workspace_pending ON nexo.ai_jobs(workspace_id) WHERE status IN ('queued','running');
REVOKE ALL ON nexo.ai_jobs FROM PUBLIC;

-- No copy of the transcript in the ledger. Bind each request to its exact revision.
CREATE FUNCTION nexo.ai_job_valid(p_job nexo.ai_jobs) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT 1 FROM nexo.records r JOIN nexo.workspaces w ON w.id=r.workspace_id
        JOIN nexo.users u ON u.id=p_job.actor_id AND u.workspace_id=w.id
        WHERE r.id=p_job.visit_id AND r.workspace_id=p_job.workspace_id AND r.kind='visits'
          AND r.revision=p_job.visit_revision AND r.body->>'status'='Borrador'
          AND NULLIF(r.body->>'audioId','') IS NULL AND NULLIF(r.body->>'transcriptionJobId','') IS NULL
          AND length(btrim(r.body->>'transcript')) BETWEEN 15 AND 10000
          AND w.active=1 AND w.ai_enabled=1 AND u.active=1
          AND (u.role='admin' OR (u.role='advisor' AND r.body->>'advisorId'=u.id))
    )
$$;
REVOKE ALL ON FUNCTION nexo.ai_job_valid(nexo.ai_jobs) FROM PUBLIC;

CREATE FUNCTION nexo.enqueue_analysis(p_token_hash text,p_visit text,p_revision bigint)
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
        AND j.visit_id=p_visit AND j.visit_revision=p_revision;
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

CREATE FUNCTION nexo.read_analysis(p_token_hash text,p_visit text,p_job text)
RETURNS TABLE(job_id text,job_status text,attempts integer,source_revision bigint,stale boolean,result jsonb,error_code text)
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
        CASE WHEN outdated THEN NULL::jsonb ELSE job.result END,job.error_code;
END;
$$;
REVOKE ALL ON FUNCTION nexo.read_analysis(text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.read_analysis(text,text,text) TO nexo_client_writer;

-- Each claim commits before the worker performs expensive I/O. SKIP LOCKED
-- avoids blocking other workers. One bounded maintenance/claim per invocation.
CREATE FUNCTION nexo.claim_analysis()
RETURNS TABLE(job_id text,lease_token text,transcript text,attempt integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; source_text text;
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
    UPDATE nexo.ai_jobs j SET status='running',attempts=j.attempts+1,
        lease_token=gen_random_uuid()::text,lease_until=clock_timestamp()+interval '90 seconds',
        error_code=NULL,updated_at=clock_timestamp() WHERE j.id=job.id RETURNING * INTO job;
    RETURN QUERY SELECT job.id,job.lease_token,source_text,job.attempts;
END;
$$;
REVOKE ALL ON FUNCTION nexo.claim_analysis() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.claim_analysis() TO nexo_ai_worker;

-- Lease fencing: an expired/replaced worker can never commit its result.
CREATE FUNCTION nexo.finish_analysis(p_job text,p_lease text,p_result jsonb,p_error text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.status='running'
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
