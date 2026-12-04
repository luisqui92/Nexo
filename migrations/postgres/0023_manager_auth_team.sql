-- Laboratory manager authentication; existing trusted authentication role.
-- All attempts (including successes) count. The global reservation bounds CPU
-- work and the number of newly created per-name rows. No IP trust or user input
-- is used as the global key. The fixed window is deliberately conservative.
CREATE FUNCTION nexo.manager_login_probe(p_name text)
RETURNS TABLE(admitted boolean,uid text,digest text,salt_hex text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE stamp bigint:=EXTRACT(EPOCH FROM statement_timestamp())::bigint; k text;
BEGIN
    IF p_name IS NULL OR length(p_name)>60 OR length(p_name)<1 THEN
        RAISE EXCEPTION 'Invalid login' USING ERRCODE='22023';
    END IF;
    INSERT INTO nexo.login_attempts AS a VALUES('v2-manager:global',1,stamp+60)
    ON CONFLICT(attempt_key) DO UPDATE SET
        failures=CASE WHEN a.reset_at<=stamp THEN 1 ELSE a.failures+1 END,
        reset_at=CASE WHEN a.reset_at<=stamp THEN stamp+60 ELSE a.reset_at END
    WHERE a.reset_at<=stamp OR a.failures<120;
    IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
    -- Global row serializes admission and bounds the cleanup work.
    DELETE FROM nexo.login_attempts WHERE attempt_key LIKE 'v2-manager:name:%' AND reset_at<=stamp;
    k:='v2-manager:name:'||encode(sha256(convert_to(p_name,'UTF8')),'hex');
    INSERT INTO nexo.login_attempts AS a VALUES(k,1,stamp+900)
    ON CONFLICT(attempt_key) DO UPDATE SET failures=a.failures+1
    WHERE a.failures<8;
    IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
    RETURN QUERY SELECT true,u.id,u.password_hash,u.salt
      FROM nexo.users u JOIN nexo.workspaces w ON w.id=u.workspace_id
      WHERE u.username=p_name AND u.active=1 AND w.active=1
        AND u.role='admin' AND u.workspace_kind='agency' AND w.kind='agency';
    IF NOT FOUND THEN RETURN QUERY SELECT true,NULL::text,NULL::text,NULL::text; END IF;
END;
$$;

-- The caller is the trusted authentication service: it verifies PBKDF2 outside
-- a transaction. Recheck the exact credential version and account before issue.
CREATE FUNCTION nexo.manager_issue_session(p_uid text,p_digest text,p_salt text,p_token_hash text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE profile jsonb;
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
    SELECT jsonb_build_object('id',u.id,'username',u.username,'name',u.name,
        'role',u.role,'workspaceId',u.workspace_id,'workspaceKind',u.workspace_kind)
      INTO profile FROM nexo.users u JOIN nexo.workspaces w ON w.id=u.workspace_id
      WHERE u.id=p_uid AND u.password_hash=p_digest AND u.salt=p_salt AND u.active=1
        AND w.active=1 AND u.role='admin' AND u.workspace_kind='agency' AND w.kind='agency'
      FOR SHARE OF u,w;
    IF NOT FOUND THEN RETURN NULL; END IF;
    INSERT INTO nexo.sessions(token_hash,user_id,expires)
    VALUES(p_token_hash,p_uid,EXTRACT(EPOCH FROM statement_timestamp())::bigint+28800);
    RETURN profile;
END;
$$;

CREATE FUNCTION nexo.manager_session_profile(p_token_hash text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('id',u.id,'username',u.username,'name',u.name,
        'role',u.role,'workspaceId',u.workspace_id,'workspaceKind',u.workspace_kind)
    FROM nexo.sessions s JOIN nexo.users u ON u.id=s.user_id
    JOIN nexo.workspaces w ON w.id=u.workspace_id
    WHERE s.token_hash=p_token_hash AND s.expires>EXTRACT(EPOCH FROM statement_timestamp())
      AND u.active=1 AND w.active=1 AND u.role='admin'
      AND u.workspace_kind='agency' AND w.kind='agency'
$$;

CREATE FUNCTION nexo.manager_revoke_session(p_token_hash text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    DELETE FROM nexo.sessions s USING nexo.users u
    WHERE s.user_id=u.id AND s.token_hash=p_token_hash
      AND u.role='admin' AND u.workspace_kind='agency'
$$;
REVOKE ALL ON FUNCTION nexo.manager_login_probe(text),nexo.manager_issue_session(text,text,text,text),
    nexo.manager_session_profile(text),nexo.manager_revoke_session(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.manager_login_probe(text),nexo.manager_issue_session(text,text,text,text),
    nexo.manager_session_profile(text),nexo.manager_revoke_session(text) TO nexo_authenticator;

-- An administrator is confined to the agency in the current session.
-- Lock the active account and workspace before management writes.
CREATE FUNCTION nexo.manager_scope(p_token text)
RETURNS TABLE(uid text,wid text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    RETURN QUERY SELECT u.id,u.workspace_id FROM nexo.sessions s
      JOIN nexo.users u ON u.id=s.user_id JOIN nexo.workspaces w ON w.id=u.workspace_id
      WHERE s.token_hash=p_token AND s.expires>EXTRACT(EPOCH FROM statement_timestamp())
        AND u.active=1 AND w.active=1 AND u.role='admin' AND u.workspace_kind='agency'
        AND w.kind='agency' FOR SHARE OF u,w,s;
    IF NOT FOUND THEN RAISE EXCEPTION 'Management session required' USING ERRCODE='NX403'; END IF;
END;
$$;
REVOKE ALL ON FUNCTION nexo.manager_scope(text) FROM PUBLIC;

CREATE FUNCTION nexo.team_public(u nexo.users)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('id',u.id,'username',u.username,'name',u.name,'role',u.role,
    'active',u.active=1,'email',u.email,'phone',u.phone,'title',u.title,
    'workspaceId',u.workspace_id,'createdAt',u.created)
$$;
REVOKE ALL ON FUNCTION nexo.team_public(nexo.users) FROM PUBLIC;

CREATE FUNCTION nexo.manager_team(p_token text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE a record; items jsonb; cursor_id text;
BEGIN
    SELECT * INTO a FROM nexo.manager_scope(p_token);
    IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL
        OR (p_after<>'' AND p_after !~ '^[A-Za-z0-9_-]{1,128}$')
    THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
    SELECT COALESCE(jsonb_agg(nexo.team_public(q.u) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
      INTO items FROM (SELECT u,u.id FROM nexo.users u WHERE u.workspace_id=a.wid
      AND u.role='advisor' AND u.workspace_kind='agency' AND u.id COLLATE "C">p_after COLLATE "C"
      ORDER BY u.id COLLATE "C" LIMIT p_limit) q;
    IF jsonb_array_length(items)=p_limit THEN cursor_id:=items->(p_limit-1)->>'id'; END IF;
    RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',cursor_id);
END;
$$;

CREATE FUNCTION nexo.manager_add_advisor(p_token text,p_login text,p_name text,p_digest text,p_salt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE a record; u nexo.users%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO a FROM nexo.manager_scope(p_token);
    IF p_login IS NULL OR p_login !~ '^[a-z0-9_.@-]{1,60}$'
       OR p_name IS NULL OR length(btrim(p_name)) NOT BETWEEN 1 AND 120 OR p_name ~ '[[:cntrl:]]'
       OR p_digest IS NULL OR p_digest !~ '^[0-9a-f]{64}$'
       OR p_salt IS NULL OR p_salt !~ '^[0-9a-f]{32}$'
    THEN RAISE EXCEPTION 'Invalid account' USING ERRCODE='NX400'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    INSERT INTO nexo.users(id,username,name,role,password_hash,salt,active,created,email,phone,title,
      avatar_color,avatar_updated,workspace_id,workspace_kind,platform_admin)
    VALUES(gen_random_uuid()::text,p_login,btrim(p_name),'advisor',p_digest,p_salt,1,stamp,'','','',
      '#164d45','',a.wid,'agency','0')
    ON CONFLICT(username) DO NOTHING RETURNING * INTO u;
    IF NOT FOUND THEN RAISE EXCEPTION 'Username unavailable' USING ERRCODE='NX409'; END IF;
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
      VALUES('create_advisor_v2',u.id,stamp,a.wid,a.uid);
    RETURN nexo.team_public(u);
END;
$$;

CREATE FUNCTION nexo.manager_advisor_change(p_token text,p_id text,p_active boolean,p_digest text,p_salt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE a record; u nexo.users%ROWTYPE; stamp text; action_name text;
BEGIN
    SELECT * INTO a FROM nexo.manager_scope(p_token);
    IF p_id IS NULL OR p_id !~ '^[A-Za-z0-9_-]{1,128}$' OR
      (p_active IS NULL AND (p_digest IS NULL OR p_digest !~ '^[0-9a-f]{64}$' OR p_salt IS NULL OR p_salt !~ '^[0-9a-f]{32}$'))
      OR (p_active IS NOT NULL AND (p_digest IS NOT NULL OR p_salt IS NOT NULL))
    THEN RAISE EXCEPTION 'Invalid management operation' USING ERRCODE='NX400'; END IF;
    SELECT * INTO u FROM nexo.users WHERE id=p_id AND workspace_id=a.wid
      AND role='advisor' AND workspace_kind='agency' FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF p_active IS NOT NULL THEN
        IF u.active=(CASE WHEN p_active THEN 1 ELSE 0 END) THEN RETURN nexo.team_public(u); END IF;
        UPDATE nexo.users SET active=CASE WHEN p_active THEN 1 ELSE 0 END WHERE id=u.id RETURNING * INTO u;
        action_name:=CASE WHEN p_active THEN 'activate_advisor_v2' ELSE 'deactivate_advisor_v2' END;
    ELSE
        UPDATE nexo.users SET password_hash=p_digest,salt=p_salt WHERE id=u.id RETURNING * INTO u;
        action_name:='reset_advisor_password_v2';
    END IF;
    -- Revocation and account change are atomic. No reassignment/deletion of CRM data.
    DELETE FROM nexo.sessions WHERE user_id=u.id;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
      VALUES(action_name,u.id,stamp,a.wid,a.uid);
    RETURN nexo.team_public(u);
END;
$$;
REVOKE ALL ON FUNCTION nexo.manager_team(text,text,integer),nexo.manager_add_advisor(text,text,text,text,text),
  nexo.manager_advisor_change(text,text,boolean,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.manager_team(text,text,integer),nexo.manager_add_advisor(text,text,text,text,text),
  nexo.manager_advisor_change(text,text,boolean,text,text) TO nexo_authenticator;
