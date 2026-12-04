-- Laboratory only. Authorize current access, never expose pending objects.
CREATE FUNCTION nexo.media_read_target(p_token_hash text,p_id text)
RETURNS TABLE(object_key text,size_bytes bigint,sha256 text,mime text,filename text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; upload nexo.media_uploads%ROWTYPE;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT m.* INTO upload FROM nexo.media_uploads m WHERE m.id=p_id
        AND m.workspace_id=actor.workspace_id AND m.status='verified';
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    PERFORM nexo.media_parent(actor.workspace_id,actor.user_id,actor.user_role,upload.record_id,false);
    RETURN QUERY SELECT upload.object_key,upload.size_bytes,upload.sha256,upload.mime,upload.filename;
END;
$$;
REVOKE ALL ON FUNCTION nexo.media_read_target(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.media_read_target(text,text) TO nexo_client_writer;
