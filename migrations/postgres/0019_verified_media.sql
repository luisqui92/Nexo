-- Laboratory only. Private object metadata; do not expose through legacy files.
ALTER TABLE nexo.media_uploads DROP CONSTRAINT media_uploads_status_check,
    ADD CHECK(status IN ('pending','cancelled','verified')),
    ADD COLUMN verified_at timestamptz,
    ADD CHECK ((status='verified')=(verified_at IS NOT NULL));

CREATE OR REPLACE FUNCTION nexo.media_metadata(p_upload nexo.media_uploads)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',p_upload.id,'recordId',p_upload.record_id,
        'recordRevision',p_upload.record_revision,'filename',p_upload.filename,'mime',p_upload.mime,
        'sizeBytes',p_upload.size_bytes,'sha256',p_upload.sha256,
        'status',CASE WHEN p_upload.status='pending' AND p_upload.expires_at<=statement_timestamp()
            THEN 'expired' ELSE p_upload.status END,
        'createdAt',p_upload.created_at,'expiresAt',p_upload.expires_at,'verifiedAt',p_upload.verified_at)
$$;
REVOKE ALL ON FUNCTION nexo.media_metadata(nexo.media_uploads) FROM PUBLIC;


-- Internal trusted-server authorization. No object key is returned by public HTTP.
-- Hold parent before upload row, matching cancellation and transfer order.
CREATE FUNCTION nexo.media_write_target(p_token_hash text,p_id text)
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
    RETURN QUERY SELECT upload.object_key,upload.size_bytes,upload.sha256,upload.mime;
END;
$$;
REVOKE ALL ON FUNCTION nexo.media_write_target(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.media_write_target(text,text) TO nexo_client_writer;

-- The trusted storage adapter alone supplies measured bytes/hash. An HTTP
-- client cannot finalize using metadata supplied in a JSON payload.
CREATE FUNCTION nexo.finalize_media(p_token_hash text,p_id text,p_size bigint,p_sha text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE target record; upload nexo.media_uploads%ROWTYPE;
BEGIN
    SELECT * INTO target FROM nexo.media_write_target(p_token_hash,p_id);
    IF p_size IS DISTINCT FROM target.size_bytes OR p_sha IS DISTINCT FROM target.sha256
    THEN RAISE EXCEPTION 'Integrity mismatch' USING ERRCODE='NX400'; END IF;
    UPDATE nexo.media_uploads m SET status='verified',verified_at=clock_timestamp()
        WHERE m.id=p_id AND m.status='pending' RETURNING * INTO upload;
    IF NOT FOUND THEN SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id; END IF;
    RETURN nexo.media_metadata(upload);
END;
$$;
REVOKE ALL ON FUNCTION nexo.finalize_media(text,text,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.finalize_media(text,text,bigint,text) TO nexo_client_writer;
