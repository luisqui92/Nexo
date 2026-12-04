-- Verified visit audio. Consent is an explicit actor attestation, not proof
-- that participants actually consented. Existing legacy audio is not replaced.
CREATE OR REPLACE FUNCTION nexo.reserve_media(p_token_hash text,p_record text,p_key text,p_filename text,p_mime text,p_size bigint,p_sha text)
RETURNS TABLE(item jsonb,created boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; parent nexo.records%ROWTYPE; upload nexo.media_uploads%ROWTYPE;
    new_id text; pending_count bigint; pending_size bigint;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_key IS NULL OR p_key !~ '^[A-Za-z0-9_-]{16,128}$'
        OR p_filename IS NULL OR length(btrim(p_filename)) NOT BETWEEN 1 AND 180
        OR p_filename ~ '[[:cntrl:]/]' OR strpos(p_filename,chr(92))>0 OR p_filename IN ('.','..')
        OR p_mime IS NULL OR p_size IS NULL OR p_size NOT BETWEEN 1 AND 83886080
        OR p_sha IS NULL OR p_sha !~ '^[0-9a-f]{64}$'
    THEN RAISE EXCEPTION 'Invalid media' USING ERRCODE='NX400'; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('media-admission',actor.workspace_id)::text,0));
    parent:=nexo.media_parent(actor.workspace_id,actor.user_id,actor.user_role,p_record,true);
    IF parent.kind='visits' AND parent.body->>'status' IS DISTINCT FROM 'Borrador'
    THEN RAISE EXCEPTION 'Visit is immutable' USING ERRCODE='NX409'; END IF;
    IF parent.kind='visits' AND (
        NULLIF(parent.body->>'recordingConsentAt','') IS NULL
        OR parent.body->>'recordingConsentById' IS DISTINCT FROM actor.user_id
        OR p_size>26214400
        OR (NULLIF(parent.body->>'audioId','') IS NOT NULL AND NOT EXISTS(
            SELECT 1 FROM nexo.media_uploads m WHERE m.id=parent.body->>'audioId'
              AND m.workspace_id=actor.workspace_id AND m.actor_id=actor.user_id AND m.request_key=p_key)))
    THEN RAISE EXCEPTION 'Recording consent or audio conflict' USING ERRCODE='NX409'; END IF;
    IF NOT (
        (parent.kind='visits' AND p_mime IN ('audio/webm','audio/mp4','audio/mpeg','audio/mp3','audio/wav','audio/x-wav','audio/m4a','audio/x-m4a'))
        OR (parent.kind IN ('clients','properties') AND p_mime IN ('image/jpeg','image/png','image/webp','application/pdf'))
    ) THEN RAISE EXCEPTION 'Invalid media type' USING ERRCODE='NX400'; END IF;
    SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.workspace_id=actor.workspace_id
        AND m.actor_id=actor.user_id AND m.request_key=p_key;
    IF FOUND THEN
        IF upload.record_id<>p_record OR upload.filename<>p_filename OR upload.mime<>p_mime
            OR upload.size_bytes<>p_size OR upload.sha256<>p_sha
        THEN RAISE EXCEPTION 'Idempotency conflict' USING ERRCODE='NX409'; END IF;
        RETURN QUERY SELECT nexo.media_metadata(upload),false;
        RETURN;
    END IF;
    SELECT count(*),COALESCE(sum(m.size_bytes),0) INTO pending_count,pending_size
        FROM nexo.media_uploads m WHERE m.workspace_id=actor.workspace_id AND m.status='pending'
            AND m.expires_at>clock_timestamp();
    IF pending_count>=20 OR pending_size+p_size>268435456
    THEN RAISE EXCEPTION 'Pending capacity' USING ERRCODE='NX429'; END IF;
    new_id:=gen_random_uuid()::text;
    INSERT INTO nexo.media_uploads(id,workspace_id,record_id,record_revision,actor_id,request_key,filename,mime,size_bytes,sha256,object_key)
        VALUES(new_id,actor.workspace_id,p_record,parent.revision,actor.user_id,p_key,p_filename,p_mime,p_size,p_sha,
            'private/'||encode(sha256(convert_to(actor.workspace_id,'UTF8')),'hex')||'/'||new_id)
        RETURNING * INTO upload;
    RETURN QUERY SELECT nexo.media_metadata(upload),true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.reserve_media(text,text,text,text,text,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.reserve_media(text,text,text,text,text,bigint,text) TO nexo_client_writer;


CREATE FUNCTION nexo.visit_recording_consent(p_token text,p_visit text,p_revision bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id
      AND r.kind='visits' FOR UPDATE;
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF v.body->>'status' IS DISTINCT FROM 'Borrador'
      OR NULLIF(v.body->>'audioId','') IS NOT NULL
      OR NULLIF(v.body->>'transcriptionJobId','') IS NOT NULL OR v.body->>'sheet' IS NOT NULL
    THEN RAISE EXCEPTION 'Evidence conflict' USING ERRCODE='NX409'; END IF;
    IF v.revision<>p_revision THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='NX409'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    PERFORM set_config('nexo.user_id',a.user_id,true);
    UPDATE nexo.records r SET body=r.body||jsonb_build_object('recordingConsentAt',stamp,
      'recordingConsentById',a.user_id,'updatedAt',stamp),updated=stamp,revision=r.revision+1
      WHERE r.id=v.id RETURNING * INTO v;
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
      VALUES('recording_consent_v2',v.id,stamp,a.workspace_id,a.user_id);
    RETURN jsonb_build_object('item',v.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',v.revision);
END;
$$;

CREATE FUNCTION nexo.link_visit_audio(p_token text,p_visit text,p_revision bigint,p_upload text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; v nexo.records%ROWTYPE; m nexo.media_uploads%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
    SELECT * INTO v FROM nexo.records r WHERE r.id=p_visit AND r.workspace_id=a.workspace_id
      AND r.kind='visits' FOR UPDATE;
    IF NOT FOUND OR (a.user_role<>'admin' AND v.body->>'advisorId' IS DISTINCT FROM a.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    SELECT * INTO m FROM nexo.media_uploads x WHERE x.id=p_upload AND x.workspace_id=a.workspace_id
      AND x.record_id=v.id AND x.actor_id=a.user_id FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF m.status<>'verified' OR m.mime NOT IN ('audio/mp4','audio/m4a','audio/x-m4a','audio/webm','audio/mpeg','audio/mp3','audio/wav','audio/x-wav')
      OR m.size_bytes>26214400 THEN RAISE EXCEPTION 'Unverified audio' USING ERRCODE='NX409'; END IF;
    IF v.body->>'audioId'=m.id AND v.body->>'audioSource'='core-v2'
    THEN RETURN jsonb_build_object('item',v.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',v.revision); END IF;
    IF v.revision<>p_revision OR m.record_revision<>p_revision
      OR v.body->>'status' IS DISTINCT FROM 'Borrador'
      OR v.body->>'recordingConsentById' IS DISTINCT FROM a.user_id
      OR NULLIF(v.body->>'recordingConsentAt','') IS NULL
      OR NULLIF(v.body->>'audioId','') IS NOT NULL
      OR NULLIF(v.body->>'transcriptionJobId','') IS NOT NULL OR v.body->>'sheet' IS NOT NULL
    THEN RAISE EXCEPTION 'Revision or evidence conflict' USING ERRCODE='NX409'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    PERFORM set_config('nexo.user_id',a.user_id,true);
    UPDATE nexo.records r SET body=r.body||jsonb_build_object('audioId',m.id,'audioSource','core-v2',
      'audioLinkedAt',stamp,'updatedAt',stamp),updated=stamp,revision=r.revision+1
      WHERE r.id=v.id RETURNING * INTO v;
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
      VALUES('link_visit_audio_v2',v.id,stamp,a.workspace_id,a.user_id);
    RETURN jsonb_build_object('item',v.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',v.revision);
END;
$$;
REVOKE ALL ON FUNCTION nexo.visit_recording_consent(text,text,bigint),nexo.link_visit_audio(text,text,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.visit_recording_consent(text,text,bigint),nexo.link_visit_audio(text,text,bigint,text) TO nexo_client_writer;

CREATE OR REPLACE FUNCTION nexo.media_write_target(p_token_hash text,p_id text)
RETURNS TABLE(object_key text,size_bytes bigint,sha256 text,mime text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; upload nexo.media_uploads%ROWTYPE; parent nexo.records%ROWTYPE;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id AND m.workspace_id=actor.workspace_id;
    IF NOT FOUND OR upload.actor_id<>actor.user_id
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    parent:=nexo.media_parent(actor.workspace_id,actor.user_id,actor.user_role,upload.record_id,true);
    SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id AND m.workspace_id=actor.workspace_id FOR UPDATE;
    IF upload.status NOT IN ('pending','verified')
        OR (upload.status='pending' AND (upload.expires_at<=clock_timestamp()
        OR parent.revision<>upload.record_revision
        OR (parent.kind='visits' AND parent.body->>'status' IS DISTINCT FROM 'Borrador')))
    THEN RAISE EXCEPTION 'Upload unavailable' USING ERRCODE='NX409'; END IF;
    IF upload.status='pending' AND parent.kind='visits' AND (
        parent.body->>'recordingConsentById' IS DISTINCT FROM actor.user_id
        OR NULLIF(parent.body->>'recordingConsentAt','') IS NULL
        OR upload.size_bytes>26214400 OR NULLIF(parent.body->>'audioId','') IS NOT NULL)
    THEN RAISE EXCEPTION 'Recording consent or audio conflict' USING ERRCODE='NX409'; END IF;
    RETURN QUERY SELECT upload.object_key,upload.size_bytes,upload.sha256,upload.mime;
END;
$$;
REVOKE ALL ON FUNCTION nexo.media_write_target(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.media_write_target(text,text) TO nexo_client_writer;

