-- Apply transactionally after 0002 in an isolated database.
-- Function owner must be trusted; no application login should own this function.
-- Return only the identity needed for authorization, never credential columns.
CREATE FUNCTION nexo.resolve_crm_session(p_token_hash text)
RETURNS TABLE (user_id text, workspace_id text, user_role text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT u.id, u.workspace_id, u.role
    FROM nexo.sessions s
    JOIN nexo.users u ON u.id = s.user_id
    JOIN nexo.workspaces w ON w.id = u.workspace_id
    WHERE s.token_hash = p_token_hash
      AND s.expires > EXTRACT(EPOCH FROM statement_timestamp())
      AND u.active = 1 AND w.active = 1
      AND u.role IN ('admin','advisor')
$$;
REVOKE ALL ON FUNCTION nexo.resolve_crm_session(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.resolve_crm_session(text) TO nexo_crm_reader;
