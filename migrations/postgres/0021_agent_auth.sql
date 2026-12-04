-- Loopback laboratory. Auth runtime is a distinct trusted role, not a CRM reader.
CREATE ROLE nexo_authenticator NOLOGIN NOSUPERUSER NOBYPASSRLS;
GRANT USAGE ON SCHEMA nexo TO nexo_authenticator;

-- All attempts (including successes) count. The global reservation bounds CPU
-- work and the number of newly created per-name rows. No IP trust or user input
-- is used as the global key. The fixed window is deliberately conservative.
CREATE FUNCTION nexo.agent_login_probe(p_name text)
RETURNS TABLE(admitted boolean,uid text,digest text,salt_hex text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE stamp bigint:=EXTRACT(EPOCH FROM statement_timestamp())::bigint; k text;
BEGIN
    IF p_name IS NULL OR length(p_name)>60 OR length(p_name)<1 THEN
        RAISE EXCEPTION 'Invalid login' USING ERRCODE='22023';
    END IF;
    INSERT INTO nexo.login_attempts AS a VALUES('v2-agent:global',1,stamp+60)
    ON CONFLICT(attempt_key) DO UPDATE SET
        failures=CASE WHEN a.reset_at<=stamp THEN 1 ELSE a.failures+1 END,
        reset_at=CASE WHEN a.reset_at<=stamp THEN stamp+60 ELSE a.reset_at END
    WHERE a.reset_at<=stamp OR a.failures<120;
    IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
    -- Global row serializes admission and bounds the cleanup work.
    DELETE FROM nexo.login_attempts WHERE attempt_key LIKE 'v2-agent:name:%' AND reset_at<=stamp;
    k:='v2-agent:name:'||encode(sha256(convert_to(p_name,'UTF8')),'hex');
    INSERT INTO nexo.login_attempts AS a VALUES(k,1,stamp+900)
    ON CONFLICT(attempt_key) DO UPDATE SET failures=a.failures+1
    WHERE a.failures<8;
    IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
    RETURN QUERY SELECT true,u.id,u.password_hash,u.salt
      FROM nexo.users u JOIN nexo.workspaces w ON w.id=u.workspace_id
      WHERE u.username=p_name AND u.active=1 AND w.active=1
        AND u.role='advisor' AND u.workspace_kind='agency' AND w.kind='agency';
    IF NOT FOUND THEN RETURN QUERY SELECT true,NULL::text,NULL::text,NULL::text; END IF;
END;
$$;

-- The caller is the trusted authentication service: it verifies PBKDF2 outside
-- a transaction. Recheck the exact credential version and account before issue.
CREATE FUNCTION nexo.agent_issue_session(p_uid text,p_digest text,p_salt text,p_token_hash text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE profile jsonb;
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
    SELECT jsonb_build_object('id',u.id,'username',u.username,'name',u.name,
        'role',u.role,'workspaceId',u.workspace_id,'workspaceKind',u.workspace_kind)
      INTO profile FROM nexo.users u JOIN nexo.workspaces w ON w.id=u.workspace_id
      WHERE u.id=p_uid AND u.password_hash=p_digest AND u.salt=p_salt AND u.active=1
        AND w.active=1 AND u.role='advisor' AND u.workspace_kind='agency' AND w.kind='agency'
      FOR SHARE OF u,w;
    IF NOT FOUND THEN RETURN NULL; END IF;
    INSERT INTO nexo.sessions(token_hash,user_id,expires)
    VALUES(p_token_hash,p_uid,EXTRACT(EPOCH FROM statement_timestamp())::bigint+28800);
    RETURN profile;
END;
$$;

CREATE FUNCTION nexo.agent_session_profile(p_token_hash text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',u.id,'username',u.username,'name',u.name,
        'role',u.role,'workspaceId',u.workspace_id,'workspaceKind',u.workspace_kind)
    FROM nexo.sessions s JOIN nexo.users u ON u.id=s.user_id
    JOIN nexo.workspaces w ON w.id=u.workspace_id
    WHERE s.token_hash=p_token_hash AND s.expires>EXTRACT(EPOCH FROM statement_timestamp())
      AND u.active=1 AND w.active=1 AND u.role='advisor'
      AND u.workspace_kind='agency' AND w.kind='agency'
$$;

CREATE FUNCTION nexo.agent_revoke_session(p_token_hash text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    DELETE FROM nexo.sessions s USING nexo.users u
    WHERE s.user_id=u.id AND s.token_hash=p_token_hash
      AND u.role='advisor' AND u.workspace_kind='agency'
$$;
REVOKE ALL ON FUNCTION nexo.agent_login_probe(text),nexo.agent_issue_session(text,text,text,text),
    nexo.agent_session_profile(text),nexo.agent_revoke_session(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.agent_login_probe(text),nexo.agent_issue_session(text,text,text,text),
    nexo.agent_session_profile(text),nexo.agent_revoke_session(text) TO nexo_authenticator;
