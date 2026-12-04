-- Verified attachments visible only under current parent permissions.
CREATE FUNCTION nexo.list_verified_media(p_token_hash text,p_record text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; result jsonb; cursor_id text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_record IS NULL
       OR p_record !~ '^[A-Za-z0-9_-]{1,128}$' OR p_after IS NULL
       OR (p_after<>'' AND p_after !~ '^[A-Za-z0-9_-]{1,128}$')
    THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
    PERFORM nexo.media_parent(actor.workspace_id,actor.user_id,actor.user_role,p_record,false);
    SELECT COALESCE(jsonb_agg(nexo.media_metadata(q.m) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
      INTO result FROM (
        SELECT m,m.id FROM nexo.media_uploads m WHERE m.workspace_id=actor.workspace_id
        AND m.record_id=p_record AND m.status='verified' AND m.id COLLATE "C">p_after COLLATE "C"
        ORDER BY m.id COLLATE "C" LIMIT p_limit
      ) q;
    IF jsonb_array_length(result)=p_limit THEN cursor_id:=result->(p_limit-1)->>'id'; END IF;
    RETURN jsonb_build_object('items',result,'limit',p_limit,'nextCursor',cursor_id);
END;
$$;
REVOKE ALL ON FUNCTION nexo.list_verified_media(text,text,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.list_verified_media(text,text,text,integer) TO nexo_client_writer;
