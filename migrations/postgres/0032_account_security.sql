-- Account self-service: verify current password in trusted auth service,
-- then recheck exact credential version and session under account lock.
CREATE FUNCTION nexo.account_security_probe(p_token text,p_role text)
RETURNS TABLE(admitted boolean,uid text,digest text,salt_hex text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE stamp bigint:=extract(epoch FROM statement_timestamp())::bigint; k text; account nexo.users%ROWTYPE;
BEGIN
 SELECT u.* INTO account FROM nexo.sessions s JOIN nexo.users u ON u.id=s.user_id
 JOIN nexo.workspaces w ON w.id=u.workspace_id
 WHERE s.token_hash=p_token AND s.expires>stamp AND u.active=1 AND w.active=1
 AND u.role=p_role AND p_role IN ('advisor','admin') AND w.kind='agency' AND u.workspace_kind='agency';
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 INSERT INTO nexo.login_attempts AS a VALUES('v2-security:global',1,stamp+60)
 ON CONFLICT(attempt_key) DO UPDATE SET
 failures=CASE WHEN a.reset_at<=stamp THEN 1 ELSE a.failures+1 END,
 reset_at=CASE WHEN a.reset_at<=stamp THEN stamp+60 ELSE a.reset_at END
 WHERE a.reset_at<=stamp OR a.failures<120;
 IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
 DELETE FROM nexo.login_attempts WHERE attempt_key LIKE 'v2-security:uid:%' AND reset_at<=stamp;
 k:='v2-security:uid:'||encode(sha256(convert_to(account.id,'UTF8')),'hex');
 INSERT INTO nexo.login_attempts AS a VALUES(k,1,stamp+900)
 ON CONFLICT(attempt_key) DO UPDATE SET failures=a.failures+1 WHERE a.failures<5;
 IF NOT FOUND THEN RETURN QUERY SELECT false,NULL::text,NULL::text,NULL::text; RETURN; END IF;
 RETURN QUERY SELECT true,account.id,account.password_hash,account.salt;
END;
$$;

CREATE FUNCTION nexo.account_security_commit(p_token text,p_role text,p_uid text,p_old_digest text,p_old_salt text,
 p_new_digest text,p_new_salt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE u nexo.users%ROWTYPE; stamp text; action_name text;
BEGIN
 IF (p_new_digest IS NULL)<>(p_new_salt IS NULL) OR
    (p_new_digest IS NOT NULL AND (p_new_digest !~ '^[0-9a-f]{64}$' OR p_new_salt !~ '^[0-9a-f]{32}$'))
 THEN RAISE EXCEPTION 'Invalid password update' USING ERRCODE='NX400'; END IF;
 SELECT * INTO u FROM nexo.users WHERE id=p_uid AND role=p_role AND role IN ('advisor','admin')
 AND workspace_kind='agency' AND active=1 FOR UPDATE;
 IF NOT FOUND OR u.password_hash IS DISTINCT FROM p_old_digest OR u.salt IS DISTINCT FROM p_old_salt
 THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 PERFORM 1 FROM nexo.workspaces WHERE id=u.workspace_id AND kind='agency' AND active=1 FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 PERFORM 1 FROM nexo.sessions WHERE token_hash=p_token AND user_id=u.id AND expires>extract(epoch FROM clock_timestamp()) FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF p_new_digest IS NOT NULL THEN
   UPDATE nexo.users SET password_hash=p_new_digest,salt=p_new_salt WHERE id=u.id;
   action_name:='self_password_change_v2';
 ELSE
   action_name:='self_revoke_sessions_v2';
 END IF;
 DELETE FROM nexo.sessions WHERE user_id=u.id;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
 INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id) VALUES(action_name,u.id,stamp,u.workspace_id,u.id);
 RETURN jsonb_build_object('ok',true,'reauthenticate',true);
END;
$$;
REVOKE ALL ON FUNCTION nexo.account_security_probe(text,text),nexo.account_security_commit(text,text,text,text,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.account_security_probe(text,text),nexo.account_security_commit(text,text,text,text,text,text,text) TO nexo_authenticator;
