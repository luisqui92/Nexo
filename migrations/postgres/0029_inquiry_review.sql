-- Manager-reviewed conversion of a public inquiry into a private CRM record.
ALTER TABLE nexo.inquiries ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK(revision>0);
ALTER TABLE nexo.inquiries ADD COLUMN client_id text;
ALTER TABLE nexo.inquiries ADD COLUMN review_request jsonb;
ALTER TABLE nexo.inquiries ADD COLUMN reviewed_at text;
ALTER TABLE nexo.inquiries ADD COLUMN reviewed_by text;
ALTER TABLE nexo.inquiries ADD FOREIGN KEY(workspace_id,client_id) REFERENCES nexo.records(workspace_id,id);
ALTER TABLE nexo.inquiries ADD FOREIGN KEY(workspace_id,reviewed_by) REFERENCES nexo.users(workspace_id,id);
CREATE INDEX core_client_phone ON nexo.records(workspace_id,(regexp_replace(COALESCE(body->>'phone',''),'[^0-9]','','g')))
 WHERE kind='clients';

CREATE FUNCTION nexo.inquiry_private(i nexo.inquiries)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('id',i.id,'publicationId',i.publication_id,'status',i.status,
 'createdAt',i.created,'contact',i.body,'revision',i.revision,'clientId',i.client_id,'reviewedAt',i.reviewed_at)
$$;
REVOKE ALL ON FUNCTION nexo.inquiry_private(nexo.inquiries) FROM PUBLIC;

CREATE FUNCTION nexo.inquiry_candidates(p_token text,p_id text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; i nexo.inquiries%ROWTYPE; items jsonb; cursor_id text; phone_key text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL OR length(p_after)>128 THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
 SELECT * INTO i FROM nexo.inquiries WHERE id=p_id AND workspace_id=a.workspace_id AND core_request_key IS NOT NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 phone_key:=regexp_replace(i.body->>'phone','[^0-9]','','g');
 SELECT COALESCE(jsonb_agg(jsonb_build_object('id',q.id,'name',q.body->'name','advisorId',q.body->'advisorId','revision',q.revision) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
 INTO items FROM (SELECT r.id,r.body,r.revision FROM nexo.records r
 WHERE r.workspace_id=a.workspace_id AND r.kind='clients'
 AND regexp_replace(COALESCE(r.body->>'phone',''),'[^0-9]','','g')=phone_key
 AND r.id COLLATE "C">p_after COLLATE "C" ORDER BY r.id COLLATE "C" LIMIT p_limit+1) q;
 IF jsonb_array_length(items)>p_limit THEN cursor_id:=items->(p_limit-1)->>'id'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',cursor_id,'inquiryRevision',i.revision);
END;
$$;

CREATE FUNCTION nexo.review_inquiry(p_token text,p_id text,p_revision bigint,p_data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; i nexo.inquiries%ROWTYPE; c nexo.records%ROWTYPE; act text; cid text; adviser text; phone_key text; stamp text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_revision IS NULL OR p_revision NOT BETWEEN 1 AND 9223372036854775806 OR p_data IS NULL OR jsonb_typeof(p_data)<>'object'
 THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
 act:=p_data->>'action';
 IF act='create' THEN
   IF p_data-ARRAY['action','advisorId','role','currency']<>'{}'::jsonb
      OR NOT (p_data ? 'advisorId') OR jsonb_typeof(p_data->'advisorId') NOT IN ('null','string')
      OR COALESCE(p_data->>'role','') NOT IN ('Comprador','Inquilino','Inversor')
      OR COALESCE(p_data->>'currency','') NOT IN ('BOB','USD')
   THEN RAISE EXCEPTION 'Invalid client' USING ERRCODE='NX400'; END IF;
 ELSIF act='link' THEN
   IF p_data-ARRAY['action','clientId']<>'{}'::jsonb OR COALESCE(p_data->>'clientId','') !~ '^[A-Za-z0-9_-]{1,128}$'
   THEN RAISE EXCEPTION 'Invalid client' USING ERRCODE='NX400'; END IF;
 ELSIF act='discard' THEN
   IF p_data<>jsonb_build_object('action','discard') THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
 ELSE RAISE EXCEPTION 'Invalid action' USING ERRCODE='NX400'; END IF;
 SELECT * INTO i FROM nexo.inquiries WHERE id=p_id AND workspace_id=a.workspace_id AND core_request_key IS NOT NULL FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 IF i.revision=p_revision+1 AND i.review_request=p_data AND i.status IN ('Convertida','Descartada')
 THEN RETURN nexo.inquiry_private(i); END IF;
 IF i.revision<>p_revision OR i.status<>'Nueva' THEN RAISE EXCEPTION 'Review conflict' USING ERRCODE='NX409'; END IF;
 IF i.body->'consent' IS DISTINCT FROM 'true'::jsonb OR i.body->>'consentAt' IS NULL THEN RAISE EXCEPTION 'Consent unavailable' USING ERRCODE='NX409'; END IF;
 phone_key:=regexp_replace(i.body->>'phone','[^0-9]','','g');
 IF phone_key IS NULL OR length(phone_key) NOT BETWEEN 7 AND 15 THEN RAISE EXCEPTION 'Invalid phone' USING ERRCODE='NX409'; END IF;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
 -- Serialize inquiry conversions for the same normalized phone within one tenant.
 IF act IN ('create','link') THEN
   PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('inquiry-phone',a.workspace_id,phone_key)::text,0));
 END IF;
 IF act='create' THEN
   adviser:=p_data->>'advisorId';
   IF adviser IS NOT NULL THEN
     PERFORM 1 FROM nexo.users WHERE id=adviser AND workspace_id=a.workspace_id AND role='advisor' AND active=1 FOR SHARE;
     IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX400'; END IF;
   END IF;
   IF EXISTS(SELECT 1 FROM nexo.records r WHERE r.workspace_id=a.workspace_id AND r.kind='clients'
     AND regexp_replace(COALESCE(r.body->>'phone',''),'[^0-9]','','g')=phone_key)
   THEN RAISE EXCEPTION 'Existing contact; review candidates' USING ERRCODE='NX409'; END IF;
   cid:=gen_random_uuid()::text;
   PERFORM set_config('nexo.user_id',a.user_id,true);
   INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision) VALUES(cid,'clients',
     jsonb_build_object('id',cid,'workspaceId',a.workspace_id,'createdById',a.user_id,'advisorId',adviser,
       'name',i.body->'name','phone',i.body->'phone','notes','','role',p_data->'role','currency',p_data->'currency',
       'createdAt',stamp,'updatedAt',stamp,'needs','[]'::jsonb,'zones','[]'::jsonb,'source','Marketplace'),
     stamp,a.workspace_id,1);
 ELSIF act='link' THEN
   SELECT * INTO c FROM nexo.records WHERE id=p_data->>'clientId' AND workspace_id=a.workspace_id AND kind='clients' FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
   IF regexp_replace(COALESCE(c.body->>'phone',''),'[^0-9]','','g')<>phone_key
   THEN RAISE EXCEPTION 'Contact does not match' USING ERRCODE='NX409'; END IF;
   cid:=c.id;
 END IF;
 UPDATE nexo.inquiries SET status=CASE WHEN act='discard' THEN 'Descartada' ELSE 'Convertida' END,
   client_id=cid,revision=revision+1,review_request=p_data,reviewed_at=stamp,reviewed_by=a.user_id
 WHERE id=i.id RETURNING * INTO i;
 INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
 VALUES('inquiry_'||act||'_v2',i.id,stamp,a.workspace_id,a.user_id);
 RETURN nexo.inquiry_private(i);
END;
$$;
REVOKE ALL ON FUNCTION nexo.inquiry_candidates(text,text,text,integer),nexo.review_inquiry(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.inquiry_candidates(text,text,text,integer),nexo.review_inquiry(text,text,bigint,jsonb) TO nexo_client_writer;

CREATE OR REPLACE FUNCTION nexo.manager_inquiries(p_token text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; items jsonb; next_id text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL OR length(p_after)>128 THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
 SELECT COALESCE(jsonb_agg(nexo.inquiry_private(q.inquiry) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
 INTO items FROM (SELECT i AS inquiry,i.id FROM nexo.inquiries i WHERE i.workspace_id=a.workspace_id AND i.core_request_key IS NOT NULL
 AND i.id COLLATE "C">p_after COLLATE "C" ORDER BY i.id COLLATE "C" LIMIT p_limit+1) q;
 IF jsonb_array_length(items)>p_limit THEN next_id:=items->(p_limit-1)->>'id'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',next_id);
END;
$$;

