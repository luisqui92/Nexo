-- Durable, single-attempt transcription queue. Laboratory only.
CREATE TABLE nexo.transcription_plans (
    workspace_id text PRIMARY KEY REFERENCES nexo.workspaces(id),
    enabled boolean NOT NULL DEFAULT false,
    model text NOT NULL CHECK(model='gpt-4o-mini-transcribe'),
    monthly_calls integer NOT NULL CHECK(monthly_calls BETWEEN 0 AND 100000),
    monthly_bytes bigint NOT NULL CHECK(monthly_bytes BETWEEN 0 AND 1099511627776)
);
CREATE TABLE nexo.transcription_usage (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    period date NOT NULL,
    calls integer NOT NULL DEFAULT 0 CHECK(calls>=0),
    bytes bigint NOT NULL DEFAULT 0 CHECK(bytes>=0),
    PRIMARY KEY(workspace_id,period)
);
CREATE TABLE nexo.transcription_jobs (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    visit_id text NOT NULL,
    upload_id text NOT NULL UNIQUE REFERENCES nexo.media_uploads(id),
    actor_id text NOT NULL,
    source_revision bigint NOT NULL CHECK(source_revision>0),
    model text NOT NULL CHECK(model='gpt-4o-mini-transcribe'),
    status text NOT NULL CHECK(status IN ('queued','running','succeeded','failed','unknown','cancelled')),
    lease text,
    deadline timestamptz,
    transcript text CHECK(length(transcript)<=150000),
    error_code text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(workspace_id,visit_id) REFERENCES nexo.records(workspace_id,id),
    FOREIGN KEY(workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id),
    CHECK ((status='running')=(lease IS NOT NULL AND deadline IS NOT NULL)),
    CHECK ((status='succeeded')=(transcript IS NOT NULL))
);
CREATE INDEX transcription_ready ON nexo.transcription_jobs(created_at,id) WHERE status='queued';
CREATE INDEX transcription_expired ON nexo.transcription_jobs(deadline,id) WHERE status='running';
CREATE INDEX transcription_tenant ON nexo.transcription_jobs(workspace_id,status);
REVOKE ALL ON nexo.transcription_plans,nexo.transcription_usage,nexo.transcription_jobs FROM PUBLIC;

CREATE FUNCTION nexo.transcription_valid(j nexo.transcription_jobs)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS(
    SELECT 1 FROM nexo.records v
    JOIN nexo.workspaces w ON w.id=v.workspace_id
    JOIN nexo.users u ON u.id=j.actor_id AND u.workspace_id=w.id
    JOIN nexo.media_uploads m ON m.id=j.upload_id AND m.record_id=v.id AND m.workspace_id=w.id
    JOIN nexo.transcription_plans p ON p.workspace_id=w.id
    WHERE v.id=j.visit_id AND v.workspace_id=j.workspace_id AND v.kind='visits'
      AND v.revision=j.source_revision AND v.body->>'status'='Borrador'
      AND v.body->>'audioId'=m.id AND v.body->>'audioSource'='core-v2'
      AND v.body->>'recordingConsentById'=m.actor_id
      AND NULLIF(v.body->>'recordingConsentAt','') IS NOT NULL
      AND m.status='verified' AND m.size_bytes BETWEEN 1 AND 25000000
      AND m.mime IN ('audio/mp4','audio/m4a','audio/x-m4a','audio/webm','audio/mpeg','audio/mp3','audio/wav','audio/x-wav')
      AND w.active=1 AND w.ai_enabled=1 AND u.active=1
      AND (u.role='admin' OR (u.role='advisor' AND v.body->>'advisorId'=u.id))
      AND p.enabled AND p.model=j.model)
$$;
REVOKE ALL ON FUNCTION nexo.transcription_valid(nexo.transcription_jobs) FROM PUBLIC;

CREATE FUNCTION nexo.enqueue_transcription(p_token text,p_visit text,p_revision bigint)
RETURNS TABLE(item jsonb,created boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; j nexo.transcription_jobs%ROWTYPE; plan nexo.transcription_plans%ROWTYPE;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('transcription-admission',a.workspace_id)::text,0));
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id AND r.kind='visits' FOR SHARE;
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF v.revision<>p_revision OR v.body->>'status' IS DISTINCT FROM 'Borrador'
       OR v.body->>'audioSource' IS DISTINCT FROM 'core-v2' OR NULLIF(v.body->>'audioId','') IS NULL
    THEN RAISE EXCEPTION 'Evidence conflict' USING ERRCODE='NX409'; END IF;
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.upload_id=v.body->>'audioId' AND t.workspace_id=a.workspace_id;
    IF FOUND THEN
        RETURN QUERY SELECT jsonb_build_object('id',j.id,'status',j.status,'sourceRevision',j.source_revision),false; RETURN;
    END IF;
    SELECT * INTO plan FROM nexo.transcription_plans p WHERE p.workspace_id=a.workspace_id AND p.enabled FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Transcription disabled' USING ERRCODE='NX403'; END IF;
    IF (SELECT count(*) FROM nexo.transcription_jobs t WHERE t.workspace_id=a.workspace_id AND t.status IN ('queued','running'))>=20
    THEN RAISE EXCEPTION 'Queue full' USING ERRCODE='NX429'; END IF;
    INSERT INTO nexo.transcription_jobs(id,workspace_id,visit_id,upload_id,actor_id,source_revision,model,status)
      VALUES(gen_random_uuid()::text,a.workspace_id,v.id,v.body->>'audioId',a.user_id,v.revision,plan.model,'queued') RETURNING * INTO j;
    IF NOT nexo.transcription_valid(j) THEN RAISE EXCEPTION 'Invalid source or consent' USING ERRCODE='NX409'; END IF;
    RETURN QUERY SELECT jsonb_build_object('id',j.id,'status',j.status,'sourceRevision',j.source_revision),true;
END;
$$;

CREATE FUNCTION nexo.read_transcription(p_token text,p_visit text,p_job text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; j nexo.transcription_jobs%ROWTYPE; stale boolean;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id AND r.kind='visits';
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.id=p_job AND t.visit_id=p_visit AND t.workspace_id=a.workspace_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    stale:=NOT nexo.transcription_valid(j);
    RETURN jsonb_build_object('id',j.id,'sourceRevision',j.source_revision,'stale',stale,
        'status',CASE WHEN j.status='running' AND j.deadline<=clock_timestamp() THEN 'unknown' ELSE j.status END,
        'text',CASE WHEN NOT stale AND j.status='succeeded' THEN j.transcript ELSE NULL END,
        'errorCode',CASE WHEN j.status='running' AND j.deadline<=clock_timestamp() THEN 'outcome_unknown' ELSE j.error_code END);
END;
$$;

CREATE FUNCTION nexo.claim_transcription()
RETURNS TABLE(job_id text,lease_token text,object_key text,size_bytes bigint,sha256 text,mime text,filename text,model text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE j nexo.transcription_jobs%ROWTYPE; m nexo.media_uploads%ROWTYPE; p nexo.transcription_plans%ROWTYPE; bucket date;
BEGIN
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.status='running' AND t.deadline<=clock_timestamp()
      ORDER BY t.deadline,t.id LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF FOUND THEN
        UPDATE nexo.transcription_jobs SET status='unknown',lease=NULL,deadline=NULL,error_code='outcome_unknown',updated_at=clock_timestamp() WHERE id=j.id;
        RETURN;
    END IF;
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.status='queued'
      ORDER BY t.created_at,t.id LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    IF NOT nexo.transcription_valid(j) THEN
        UPDATE nexo.transcription_jobs SET status='cancelled',error_code='source_changed',updated_at=clock_timestamp() WHERE id=j.id;
        RETURN;
    END IF;
    SELECT * INTO m FROM nexo.media_uploads WHERE id=j.upload_id;
    SELECT * INTO p FROM nexo.transcription_plans WHERE workspace_id=j.workspace_id FOR SHARE;
    bucket:=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    INSERT INTO nexo.transcription_usage(workspace_id,period) VALUES(j.workspace_id,bucket) ON CONFLICT DO NOTHING;
    UPDATE nexo.transcription_usage u SET calls=u.calls+1,bytes=u.bytes+m.size_bytes
      WHERE u.workspace_id=j.workspace_id AND u.period=bucket AND p.enabled
      AND u.calls<p.monthly_calls AND u.bytes+m.size_bytes<=p.monthly_bytes;
    IF NOT FOUND THEN
        UPDATE nexo.transcription_jobs SET status='failed',error_code='quota_exhausted',updated_at=clock_timestamp() WHERE id=j.id;
        RETURN;
    END IF;
    UPDATE nexo.transcription_jobs SET status='running',lease=gen_random_uuid()::text,
        deadline=clock_timestamp()+interval '5 minutes',updated_at=clock_timestamp() WHERE id=j.id RETURNING * INTO j;
    RETURN QUERY SELECT j.id,j.lease,m.object_key,m.size_bytes,m.sha256,m.mime,m.filename,j.model;
END;
$$;

CREATE FUNCTION nexo.transcription_dispatch_allowed(p_job text,p_lease text)
RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
 SELECT EXISTS(SELECT 1 FROM nexo.transcription_jobs j WHERE j.id=p_job AND j.status='running'
    AND j.lease=p_lease AND j.deadline>clock_timestamp()+interval '190 seconds'
    AND nexo.transcription_valid(j))
$$;

CREATE FUNCTION nexo.finish_transcription(p_job text,p_lease text,p_text text,p_error text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE j nexo.transcription_jobs%ROWTYPE;
BEGIN
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.id=p_job AND t.status='running'
       AND t.lease=p_lease AND t.deadline>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR j.deadline<=clock_timestamp() THEN RETURN false; END IF;
    IF NOT nexo.transcription_valid(j) THEN
        UPDATE nexo.transcription_jobs SET status='cancelled',lease=NULL,deadline=NULL,error_code='source_changed',updated_at=clock_timestamp() WHERE id=j.id;
        RETURN false;
    END IF;
    IF p_error IS NULL THEN
        IF p_text IS NULL OR length(btrim(p_text)) NOT BETWEEN 1 AND 150000
        THEN RAISE EXCEPTION 'Invalid transcript' USING ERRCODE='NX400'; END IF;
        UPDATE nexo.transcription_jobs SET status='succeeded',transcript=p_text,lease=NULL,deadline=NULL,updated_at=clock_timestamp() WHERE id=j.id;
    ELSE
        IF p_text IS NOT NULL OR p_error NOT IN ('preparation_failed','outcome_unknown','provider_rejected')
        THEN RAISE EXCEPTION 'Invalid outcome' USING ERRCODE='NX400'; END IF;
        UPDATE nexo.transcription_jobs SET status=CASE WHEN p_error='outcome_unknown' THEN 'unknown' ELSE 'failed' END,
          error_code=p_error,lease=NULL,deadline=NULL,updated_at=clock_timestamp() WHERE id=j.id;
    END IF;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.enqueue_transcription(text,text,bigint),nexo.read_transcription(text,text,text),
 nexo.claim_transcription(),nexo.transcription_dispatch_allowed(text,text),nexo.finish_transcription(text,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.enqueue_transcription(text,text,bigint),nexo.read_transcription(text,text,text) TO nexo_client_writer;
GRANT EXECUTE ON FUNCTION nexo.claim_transcription(),nexo.transcription_dispatch_allowed(text,text),
 nexo.finish_transcription(text,text,text,text) TO nexo_provider_worker;
