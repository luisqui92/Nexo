-- Review a successful transcription without replacing the source object or provider result.
CREATE FUNCTION nexo.reviewed_audio(v nexo.records)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT COALESCE(v.body->>'audioSource'='core-v2'
   AND v.body->>'transcriptSource'='audio_reviewed'
   AND NULLIF(v.body->>'transcriptReviewedAt','') IS NOT NULL
   AND NULLIF(v.body->>'transcriptReviewedById','') IS NOT NULL
   AND NULLIF(v.body->>'transcriptionJobId','') IS NULL
   AND length(btrim(v.body->>'transcript')) BETWEEN 15 AND 10000
   AND EXISTS(SELECT 1 FROM nexo.transcription_jobs j
     JOIN nexo.media_uploads m ON m.id=j.upload_id AND m.workspace_id=j.workspace_id
     WHERE j.id=v.body->>'reviewedTranscriptionId' AND j.visit_id=v.id
       AND j.workspace_id=v.workspace_id AND j.status='succeeded'
       AND j.upload_id=v.body->>'audioId' AND m.record_id=v.id AND m.status='verified'
       AND v.body->>'recordingConsentById'=m.actor_id
       AND NULLIF(v.body->>'recordingConsentAt','') IS NOT NULL),false)
$$;
REVOKE ALL ON FUNCTION nexo.reviewed_audio(nexo.records) FROM PUBLIC;

CREATE FUNCTION nexo.visit_evidence_ready(v nexo.records)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT (NULLIF(v.body->>'audioId','') IS NULL AND NULLIF(v.body->>'transcriptionJobId','') IS NULL)
   OR nexo.reviewed_audio(v)
$$;
REVOKE ALL ON FUNCTION nexo.visit_evidence_ready(nexo.records) FROM PUBLIC;

CREATE FUNCTION nexo.review_transcription(p_token text,p_visit text,p_revision bigint,p_job text,p_text text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; j nexo.transcription_jobs%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 OR p_text IS NULL OR length(btrim(p_text)) NOT BETWEEN 15 AND 10000
    THEN RAISE EXCEPTION 'Invalid review' USING ERRCODE='NX400'; END IF;
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id AND r.kind='visits' FOR UPDATE;
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.id=p_job AND t.visit_id=v.id
      AND t.workspace_id=a.workspace_id AND t.upload_id=v.body->>'audioId' FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF v.body->>'status' IS DISTINCT FROM 'Borrador' OR v.body->>'sheet' IS NOT NULL
    THEN RAISE EXCEPTION 'Evidence conflict' USING ERRCODE='NX409'; END IF;
    IF nexo.reviewed_audio(v) AND v.body->>'reviewedTranscriptionId'=j.id
       AND v.body->>'transcript'=btrim(p_text) AND v.body->>'transcriptReviewedById'=a.user_id
       AND (v.revision=p_revision OR v.revision-1=p_revision)
    THEN RETURN jsonb_build_object('item',v.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',v.revision); END IF;
    IF v.revision<>p_revision OR j.status<>'succeeded'
       OR NOT (nexo.transcription_valid(j) OR (nexo.reviewed_audio(v) AND v.body->>'reviewedTranscriptionId'=j.id))
    THEN RAISE EXCEPTION 'Revision or source conflict' USING ERRCODE='NX409'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    PERFORM set_config('nexo.user_id',a.user_id,true);
    UPDATE nexo.records r SET body=r.body||jsonb_build_object('transcript',btrim(p_text),
      'transcriptSource','audio_reviewed','reviewedTranscriptionId',j.id,
      'transcriptReviewedAt',stamp,'transcriptReviewedById',a.user_id,'updatedAt',stamp),
      updated=stamp,revision=r.revision+1 WHERE r.id=v.id RETURNING * INTO v;
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
      VALUES('review_transcription_v2',v.id,stamp,a.workspace_id,a.user_id);
    RETURN jsonb_build_object('item',v.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',v.revision);
END;
$$;
REVOKE ALL ON FUNCTION nexo.review_transcription(text,text,bigint,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.review_transcription(text,text,bigint,text,text) TO nexo_client_writer;

CREATE OR REPLACE FUNCTION nexo.ai_job_valid(p_job nexo.ai_jobs) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT 1 FROM nexo.records r JOIN nexo.workspaces w ON w.id=r.workspace_id
        JOIN nexo.users u ON u.id=p_job.actor_id AND u.workspace_id=w.id
        WHERE r.id=p_job.visit_id AND r.workspace_id=p_job.workspace_id AND r.kind='visits'
          AND r.revision=p_job.visit_revision AND r.body->>'status'='Borrador'
          AND nexo.visit_evidence_ready(r)
          AND length(btrim(r.body->>'transcript')) BETWEEN 15 AND 10000
          AND w.active=1 AND w.ai_enabled=1 AND u.active=1
          AND (u.role='admin' OR (u.role='advisor' AND r.body->>'advisorId'=u.id))
    )
$$;
REVOKE ALL ON FUNCTION nexo.ai_job_valid(nexo.ai_jobs) FROM PUBLIC;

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
       OR NOT nexo.visit_evidence_ready(visit)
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
       OR NOT nexo.visit_evidence_ready(visit)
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


CREATE OR REPLACE FUNCTION nexo.confirm_visit(p_token_hash text,p_id text,p_revision bigint,p_sheet jsonb,p_update_client boolean,p_followup boolean)
RETURNS TABLE(item jsonb,revision bigint,client_updated boolean,event_id text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    visit nexo.records%ROWTYPE;
    customer nexo.records%ROWTYPE;
    prop nexo.records%ROWTYPE;
    client_id text;
    property_id text;
    advisor_id text;
    stamp text;
    changed boolean := false;
    new_event text;
    preferences jsonb;
    merged jsonb;
    field text;
    follow_date text;
    next_step text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 OR p_update_client IS NULL OR p_followup IS NULL
    THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
    PERFORM nexo.validate_visit_sheet(p_sheet);

    -- Read immutable references first; acquire client lock before visit lock,
    -- matching transfer_client. Recheck all facts after locks are acquired.
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_id AND r.kind='visits'
        AND r.workspace_id=actor.workspace_id;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    client_id:=visit.body->>'clientId'; property_id:=visit.body->>'propertyId';
    SELECT r.* INTO customer FROM nexo.records r WHERE r.id=client_id AND r.kind='clients'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid client link' USING ERRCODE='NX409'; END IF;
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_id AND r.kind='visits'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF visit.revision<>p_revision OR visit.body->>'status' IS DISTINCT FROM 'Borrador'
       OR visit.body->>'clientId' IS DISTINCT FROM client_id OR visit.body->>'propertyId' IS DISTINCT FROM property_id
    THEN RAISE EXCEPTION 'Revision or status conflict' USING ERRCODE='NX409'; END IF;
    IF NOT nexo.visit_evidence_ready(visit)
    THEN RAISE EXCEPTION 'Evidence workflow not migrated' USING ERRCODE='NX409'; END IF;
    advisor_id:=NULLIF(customer.body->>'advisorId','');
    IF advisor_id IS DISTINCT FROM NULLIF(visit.body->>'advisorId','')
        OR (actor.user_role<>'admin' AND advisor_id IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Invalid responsibility' USING ERRCODE='NX409'; END IF;
    SELECT r.* INTO prop FROM nexo.records r WHERE r.id=property_id AND r.kind='properties'
        AND r.workspace_id=actor.workspace_id FOR SHARE;
    IF NOT FOUND OR (advisor_id IS NOT NULL AND NOT COALESCE(jsonb_typeof(prop.body->'advisorIds')='array'
        AND (prop.body->'advisorIds') ? advisor_id,false))
    THEN RAISE EXCEPTION 'Invalid property link' USING ERRCODE='NX409'; END IF;

    next_step:=NULLIF(btrim(p_sheet->>'nextStep'),'');
    follow_date:=p_sheet->>'followUp';
    IF p_followup AND (next_step IS NULL OR follow_date IS NULL)
    THEN RAISE EXCEPTION 'Follow-up requires date and title' USING ERRCODE='NX400'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    PERFORM set_config('nexo.user_id',actor.user_id,true);

    IF p_update_client THEN
        preferences:='{}'::jsonb;
        FOREACH field IN ARRAY ARRAY['needs','zones'] LOOP
            IF jsonb_typeof(COALESCE(customer.body->field,'[]'::jsonb))<>'array'
            THEN RAISE EXCEPTION 'Invalid existing preferences' USING ERRCODE='NX409'; END IF;
            SELECT COALESCE(jsonb_agg(value ORDER BY first_pos),'[]'::jsonb) INTO merged
                FROM (SELECT value,min(ord) AS first_pos FROM jsonb_array_elements(
                    COALESCE(customer.body->field,'[]'::jsonb)||COALESCE(p_sheet->field,'[]'::jsonb))
                    WITH ORDINALITY AS a(value,ord) GROUP BY value) s;
            IF jsonb_array_length(merged)>100 OR EXISTS (SELECT 1 FROM jsonb_array_elements(merged) e WHERE jsonb_typeof(e)<>'string')
            THEN RAISE EXCEPTION 'Invalid merged preferences' USING ERRCODE='NX409'; END IF;
            preferences:=preferences||jsonb_build_object(field,merged);
        END LOOP;
        -- Do not attach a new budget to an old, potentially different currency.
        IF p_sheet->>'budget' IS NOT NULL THEN
            IF p_sheet->>'currency' IS NULL THEN RAISE EXCEPTION 'Budget requires currency' USING ERRCODE='NX400'; END IF;
            preferences:=preferences||jsonb_build_object('budget',p_sheet->'budget','currency',p_sheet->'currency');
        END IF;
        IF customer.body||preferences IS DISTINCT FROM customer.body THEN
            UPDATE nexo.records r SET body=r.body||preferences||jsonb_build_object('updatedAt',stamp),
                updated=stamp,revision=r.revision+1 WHERE r.id=customer.id AND r.workspace_id=actor.workspace_id;
            changed:=true;
        END IF;
    END IF;
    IF p_followup THEN
        new_event:=gen_random_uuid()::text;
        INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision)
        VALUES(new_event,'events',jsonb_build_object('id',new_event,'workspaceId',actor.workspace_id,
            'title',next_step,'date',follow_date||'T09:00','type','Seguimiento','status','Pendiente',
            'clientId',client_id,'propertyId',property_id,'visitId',p_id,'advisorId',advisor_id,
            'createdById',actor.user_id,'notes','Desde hoja de visita','createdAt',stamp,'updatedAt',stamp),
            stamp,actor.workspace_id,1);
        INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
            VALUES('create_followup_v2',new_event,stamp,actor.workspace_id,actor.user_id);
    END IF;
    UPDATE nexo.records r SET body=r.body||jsonb_build_object('sheet',p_sheet,'status','Confirmada',
        'confirmedAt',stamp,'confirmedById',actor.user_id,'updatedAt',stamp),
        updated=stamp,revision=r.revision+1 WHERE r.id=p_id AND r.workspace_id=actor.workspace_id
        RETURNING r.* INTO visit;
    RETURN QUERY SELECT visit.body||jsonb_build_object('workspaceId',actor.workspace_id),visit.revision,changed,new_event;
END;
$$;
REVOKE ALL ON FUNCTION nexo.confirm_visit(text,text,bigint,jsonb,boolean,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.confirm_visit(text,text,bigint,jsonb,boolean,boolean) TO nexo_client_writer;

CREATE OR REPLACE FUNCTION nexo.read_transcription(p_token text,p_visit text,p_job text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; j nexo.transcription_jobs%ROWTYPE; stale boolean; reviewed boolean;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id AND r.kind='visits';
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    SELECT * INTO j FROM nexo.transcription_jobs t WHERE t.id=p_job AND t.visit_id=p_visit AND t.workspace_id=a.workspace_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    reviewed:=nexo.reviewed_audio(v) AND v.body->>'reviewedTranscriptionId'=j.id;
    stale:=NOT (nexo.transcription_valid(j) OR reviewed);
    RETURN jsonb_build_object('id',j.id,'sourceRevision',j.source_revision,'stale',stale,'reviewed',reviewed,
        'status',CASE WHEN j.status='running' AND j.deadline<=clock_timestamp() THEN 'unknown' ELSE j.status END,
        'text',CASE WHEN NOT stale AND j.status='succeeded' THEN j.transcript ELSE NULL END,
        'errorCode',CASE WHEN j.status='running' AND j.deadline<=clock_timestamp() THEN 'outcome_unknown' ELSE j.error_code END);
END;
$$;

