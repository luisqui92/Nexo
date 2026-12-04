-- Laboratory only: metadata reservations, NOT uploaded or verified files.
-- Keep imported nexo.files unchanged; bytes are never accepted by these functions.
CREATE TABLE nexo.media_uploads (
    id text PRIMARY KEY,
    workspace_id text NOT NULL,
    record_id text NOT NULL,
    record_revision bigint NOT NULL CHECK(record_revision>0),
    actor_id text NOT NULL,
    request_key text NOT NULL CHECK(length(request_key) BETWEEN 16 AND 128),
    filename text NOT NULL CHECK(length(filename) BETWEEN 1 AND 180),
    mime text NOT NULL,
    size_bytes bigint NOT NULL CHECK(size_bytes BETWEEN 1 AND 83886080),
    sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
    object_key text NOT NULL UNIQUE,
    status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','cancelled')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '15 minutes'),
    UNIQUE(workspace_id,actor_id,request_key),
    FOREIGN KEY(workspace_id,record_id) REFERENCES nexo.records(workspace_id,id),
    FOREIGN KEY(workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id)
);
CREATE INDEX media_uploads_pending ON nexo.media_uploads(workspace_id,expires_at) WHERE status='pending';
CREATE INDEX media_uploads_record ON nexo.media_uploads(workspace_id,record_id,id);
REVOKE ALL ON nexo.media_uploads FROM PUBLIC;

CREATE FUNCTION nexo.media_parent(p_workspace text,p_user text,p_role text,p_record text,p_write boolean)
RETURNS nexo.records
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE parent nexo.records%ROWTYPE;
BEGIN
    SELECT r.* INTO parent FROM nexo.records r WHERE r.workspace_id=p_workspace AND r.id=p_record
        AND r.kind IN ('clients','properties','visits') FOR SHARE;
    IF NOT FOUND OR (p_role<>'admin' AND (p_role<>'advisor' OR NOT COALESCE(
        CASE WHEN parent.kind='properties' THEN (parent.body->'advisorIds') ? p_user
            ELSE parent.body->>'advisorId'=p_user END,false)))
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF p_write AND parent.kind='properties' AND p_role<>'admin'
        AND NOT EXISTS(SELECT 1 FROM nexo.users u WHERE u.id=p_user AND u.workspace_id=p_workspace AND u.workspace_kind='independent')
    THEN RAISE EXCEPTION 'Property manager required' USING ERRCODE='NX403'; END IF;
    RETURN parent;
END;
$$;
REVOKE ALL ON FUNCTION nexo.media_parent(text,text,text,text,boolean) FROM PUBLIC;

CREATE FUNCTION nexo.media_metadata(p_upload nexo.media_uploads)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',p_upload.id,'recordId',p_upload.record_id,
        'recordRevision',p_upload.record_revision,'filename',p_upload.filename,'mime',p_upload.mime,
        'sizeBytes',p_upload.size_bytes,'sha256',p_upload.sha256,
        'status',CASE WHEN p_upload.status='pending' AND p_upload.expires_at<=statement_timestamp()
            THEN 'expired' ELSE p_upload.status END,
        'createdAt',p_upload.created_at,'expiresAt',p_upload.expires_at)
$$;
REVOKE ALL ON FUNCTION nexo.media_metadata(nexo.media_uploads) FROM PUBLIC;

CREATE FUNCTION nexo.reserve_media(p_token_hash text,p_record text,p_key text,p_filename text,p_mime text,p_size bigint,p_sha text)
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

CREATE FUNCTION nexo.read_media(p_token_hash text,p_id text,p_cancel boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; upload nexo.media_uploads%ROWTYPE;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id AND m.workspace_id=actor.workspace_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    PERFORM nexo.media_parent(actor.workspace_id,actor.user_id,actor.user_role,upload.record_id,p_cancel);
    IF p_cancel THEN
        UPDATE nexo.media_uploads m SET status='cancelled' WHERE m.id=p_id AND m.workspace_id=actor.workspace_id
            AND m.status='pending' AND m.expires_at>clock_timestamp() RETURNING * INTO upload;
        IF NOT FOUND THEN
            SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id AND m.workspace_id=actor.workspace_id;
        END IF;
    END IF;
    RETURN nexo.media_metadata(upload);
END;
$$;
REVOKE ALL ON FUNCTION nexo.read_media(text,text,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.read_media(text,text,boolean) TO nexo_client_writer;
