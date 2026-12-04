-- Explicit opt-in: imported publications remain invisible until reviewed in Core v2.
ALTER TABLE nexo.publications ADD COLUMN core_reviewed boolean NOT NULL DEFAULT false;
ALTER TABLE nexo.publications ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK(revision>0);
ALTER TABLE nexo.inquiries ADD COLUMN core_request_key text;
ALTER TABLE nexo.inquiries ADD COLUMN core_digest text;
CREATE UNIQUE INDEX core_inquiry_retry ON nexo.inquiries(publication_id,core_request_key) WHERE core_request_key IS NOT NULL;
CREATE INDEX core_public_catalog ON nexo.publications(id COLLATE "C") WHERE core_reviewed AND status='published' AND blocked=0;
CREATE INDEX core_inquiry_inbox ON nexo.inquiries(workspace_id,id COLLATE "C") WHERE core_request_key IS NOT NULL;

CREATE FUNCTION nexo.public_listing_projection(p nexo.publications)
RETURNS jsonb LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('id',p.id,'title',p.body->'title','zone',p.body->'zone','city',p.body->'city',
  'operation',p.body->'operation','type',p.body->'type','currency',p.body->'currency','price',p.body->'price',
  'area',p.body->'area','bedrooms',p.body->'bedrooms','bathrooms',p.body->'bathrooms','parking',p.body->'parking',
  'description',p.body->'description','company',p.body->'company','updatedAt',p.updated,'photos','[]'::jsonb)
$$;
REVOKE ALL ON FUNCTION nexo.public_listing_projection(nexo.publications) FROM PUBLIC;

CREATE FUNCTION nexo.manage_listing(p_token text,p_property text,p_property_revision bigint,p_revision bigint,p_data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; r nexo.records%ROWTYPE; p nexo.publications%ROWTYPE; snapshot jsonb; company text; stamp text; k text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_property_revision IS NULL OR p_property_revision<1 OR p_revision IS NULL OR p_revision<0
    OR p_data IS NULL OR jsonb_typeof(p_data)<>'object'
    OR p_data-ARRAY['status','city','description','confirmPublication']<>'{}'::jsonb
    OR COALESCE(p_data->>'status','') NOT IN ('draft','published','paused')
 THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
 SELECT * INTO r FROM nexo.records WHERE id=p_property AND workspace_id=a.workspace_id AND kind='properties' FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 IF r.revision<>p_property_revision THEN RAISE EXCEPTION 'Property changed' USING ERRCODE='NX409'; END IF;
 SELECT * INTO p FROM nexo.publications WHERE property_id=r.id AND workspace_id=a.workspace_id FOR UPDATE;
 IF (FOUND AND p.revision<>p_revision) OR (NOT FOUND AND p_revision<>0) THEN
   RAISE EXCEPTION 'Publication changed' USING ERRCODE='NX409';
 END IF;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
 IF p_data->>'status'='paused' THEN
   IF p.id IS NULL OR p_data<>jsonb_build_object('status','paused') THEN RAISE EXCEPTION 'Invalid pause' USING ERRCODE='NX400'; END IF;
   UPDATE nexo.publications SET status='paused',updated=stamp,revision=revision+1 WHERE id=p.id RETURNING * INTO p;
 ELSE
   IF jsonb_typeof(p_data->'city') IS DISTINCT FROM 'string' OR length(btrim(p_data->>'city')) NOT BETWEEN 1 AND 100
      OR jsonb_typeof(p_data->'description') IS DISTINCT FROM 'string' OR length(p_data->>'description')>4000
      OR COALESCE(r.body->>'demo','false')<>'false'
      OR COALESCE(r.body->>'title','')='' OR length(r.body->>'title')>180
      OR COALESCE(r.body->>'zone','')='' OR length(r.body->>'zone')>180
      OR COALESCE(r.body->>'operation','') NOT IN ('Venta','Alquiler')
      OR COALESCE(r.body->>'type','') NOT IN ('Departamento','Casa','Terreno','Oficina','Local comercial')
      OR COALESCE(r.body->>'currency','') NOT IN ('USD','BOB')
      OR jsonb_typeof(r.body->'price') IS DISTINCT FROM 'number'
   THEN RAISE EXCEPTION 'Invalid listing' USING ERRCODE='NX400'; END IF;
   IF (r.body->>'price')::numeric NOT BETWEEN .01 AND 1000000000000 THEN RAISE EXCEPTION 'Invalid price' USING ERRCODE='NX400'; END IF;
   IF p_data->>'status'='published' AND (p_data->'confirmPublication' IS DISTINCT FROM 'true'::jsonb
       OR r.body->>'status' IS DISTINCT FROM 'Disponible' OR COALESCE(p.blocked,0)<>0)
   THEN RAISE EXCEPTION 'Publication not allowed' USING ERRCODE='NX409'; END IF;
   SELECT name INTO company FROM nexo.workspaces WHERE id=a.workspace_id;
   snapshot:=jsonb_build_object('title',r.body->'title','zone',r.body->'zone','city',btrim(p_data->>'city'),
       'operation',r.body->'operation','type',r.body->'type','currency',r.body->'currency','price',r.body->'price',
       'description',p_data->>'description','company',company);
   -- Only numeric optional fields; never copy CRM notes, addresses, owners, files or internal identifiers.
   FOR k IN SELECT unnest(ARRAY['area','bedrooms','bathrooms','parking']) LOOP
      IF jsonb_typeof(r.body->k)='number' THEN
         IF (r.body->>k)::numeric BETWEEN 0 AND (CASE WHEN k='area' THEN 1000000000000 ELSE 30 END)
         THEN snapshot:=snapshot||jsonb_build_object(k,r.body->k); END IF;
      END IF;
   END LOOP;
   INSERT INTO nexo.publications(id,property_id,workspace_id,publisher_id,status,blocked,body,created,updated,core_reviewed,revision)
     VALUES(COALESCE(p.id,gen_random_uuid()::text),r.id,a.workspace_id,a.user_id,p_data->>'status',COALESCE(p.blocked,0),snapshot,stamp,stamp,true,1)
     ON CONFLICT(property_id) DO UPDATE SET body=excluded.body,status=excluded.status,updated=excluded.updated,
       publisher_id=excluded.publisher_id,core_reviewed=true,revision=nexo.publications.revision+1 RETURNING * INTO p;
 END IF;
 INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
 VALUES('marketplace_'||p.status||'_v2',r.id,stamp,a.workspace_id,a.user_id);
 RETURN jsonb_build_object('id',p.id,'propertyId',r.id,'status',p.status,'revision',p.revision,
     'blocked',p.blocked=1,'propertyRevision',r.revision,'listing',nexo.public_listing_projection(p));
END;
$$;

CREATE FUNCTION nexo.manager_listing(p_token text,p_property text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; r nexo.records%ROWTYPE; p nexo.publications%ROWTYPE;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 SELECT * INTO r FROM nexo.records WHERE id=p_property AND workspace_id=a.workspace_id AND kind='properties';
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 SELECT * INTO p FROM nexo.publications WHERE property_id=r.id AND workspace_id=a.workspace_id;
 RETURN jsonb_build_object('id',p.id,'propertyId',r.id,'status',p.status,'revision',COALESCE(p.revision,0),
  'blocked',COALESCE(p.blocked,0)=1,'propertyRevision',r.revision,'reviewed',COALESCE(p.core_reviewed,false),
  'listing',CASE WHEN p.core_reviewed THEN nexo.public_listing_projection(p) ELSE NULL END);
END;
$$;

CREATE FUNCTION nexo.public_catalog(p_id text,p_after text,p_limit integer,p_filters jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE items jsonb; next_id text;
BEGIN
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL OR length(p_after)>128
    OR p_filters IS NULL OR jsonb_typeof(p_filters)<>'object'
    OR p_filters-ARRAY['city','operation','type','currency']<>'{}'::jsonb
 THEN RAISE EXCEPTION 'Invalid filter' USING ERRCODE='NX400'; END IF;
 SELECT COALESCE(jsonb_agg(nexo.public_listing_projection(q.p) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
 INTO items FROM (
   SELECT p,p.id FROM nexo.publications p JOIN nexo.workspaces w ON w.id=p.workspace_id
   JOIN nexo.records r ON r.id=p.property_id AND r.workspace_id=p.workspace_id
   JOIN nexo.users u ON u.id=p.publisher_id AND u.workspace_id=p.workspace_id
   WHERE p.core_reviewed AND p.status='published' AND p.blocked=0 AND w.active=1 AND u.active=1
   AND r.kind='properties' AND r.body->>'status'='Disponible'
   AND COALESCE(r.body->>'demo','false')='false'
   AND (p_id IS NULL OR p.id=p_id) AND p.id COLLATE "C">p_after COLLATE "C"
   AND NOT EXISTS(SELECT 1 FROM jsonb_each_text(p_filters) f WHERE lower(p.body->>f.key) IS DISTINCT FROM lower(f.value))
   ORDER BY p.id COLLATE "C" LIMIT p_limit+1
 ) q;
 IF p_id IS NOT NULL THEN
   IF jsonb_array_length(items)=0 THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
   RETURN items->0;
 END IF;
 IF jsonb_array_length(items)>p_limit THEN next_id:=items->(p_limit-1)->>'id'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',next_id);
END;
$$;

CREATE FUNCTION nexo.capture_inquiry(p_id text,p_key text,p_digest text,p_data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE p nexo.publications%ROWTYPE; old nexo.inquiries%ROWTYPE; stamp text; bucket text; allowed integer;
BEGIN
 IF p_key IS NULL OR p_key !~ '^[A-Za-z0-9_-]{16,128}$' OR p_digest IS NULL OR p_digest !~ '^[0-9a-f]{64}$'
 OR p_data IS NULL OR jsonb_typeof(p_data)<>'object' OR p_data-ARRAY['name','phone','message','consent']<>'{}'::jsonb
 OR p_data->'consent' IS DISTINCT FROM 'true'::jsonb
 OR jsonb_typeof(p_data->'name') IS DISTINCT FROM 'string' OR length(btrim(p_data->>'name')) NOT BETWEEN 1 AND 120
 OR jsonb_typeof(p_data->'phone') IS DISTINCT FROM 'string' OR p_data->>'phone' !~ '^\\+?[0-9]{7,15}$'
 OR jsonb_typeof(p_data->'message') IS DISTINCT FROM 'string' OR length(p_data->>'message')>2000
 THEN RAISE EXCEPTION 'Invalid inquiry' USING ERRCODE='NX400'; END IF;
 -- Same lock order as publication writer: property before publication.
 PERFORM 1 FROM nexo.records r JOIN nexo.publications pub ON pub.property_id=r.id AND pub.workspace_id=r.workspace_id
 WHERE pub.id=p_id FOR SHARE OF r;
 SELECT * INTO p FROM nexo.publications WHERE id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 PERFORM nexo.public_catalog(p_id,'',1,'{}'::jsonb);
 SELECT * INTO old FROM nexo.inquiries WHERE publication_id=p.id AND core_request_key=p_key;
 IF FOUND THEN
   IF old.core_digest<>p_digest THEN RAISE EXCEPTION 'Request conflict' USING ERRCODE='NX409'; END IF;
   RETURN jsonb_build_object('ok',true);
 END IF;
 -- Fixed global and per-listing hourly counters, never trust forwarded client IP.
 FOREACH bucket IN ARRAY ARRAY['core-market-global','core-market-listing:'||p.id] LOOP
   allowed:=CASE WHEN bucket='core-market-global' THEN 500 ELSE 30 END;
   INSERT INTO nexo.api_rate_limits(rate_key,count,reset_at)
     VALUES(bucket,1,(floor(extract(epoch FROM clock_timestamp())/3600)+1)::bigint*3600)
   ON CONFLICT(rate_key) DO UPDATE SET count=CASE WHEN nexo.api_rate_limits.reset_at<=extract(epoch FROM clock_timestamp()) THEN 1 ELSE nexo.api_rate_limits.count+1 END,
       reset_at=CASE WHEN nexo.api_rate_limits.reset_at<=extract(epoch FROM clock_timestamp()) THEN excluded.reset_at ELSE nexo.api_rate_limits.reset_at END
   WHERE nexo.api_rate_limits.reset_at<=extract(epoch FROM clock_timestamp()) OR nexo.api_rate_limits.count<allowed;
   IF NOT FOUND THEN RAISE EXCEPTION 'Rate limit' USING ERRCODE='NX429'; END IF;
 END LOOP;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
 INSERT INTO nexo.inquiries(id,publication_id,workspace_id,publisher_id,body,status,created,core_request_key,core_digest)
 VALUES(gen_random_uuid()::text,p.id,p.workspace_id,p.publisher_id,p_data||jsonb_build_object('consentAt',stamp,'propertyTitle',p.body->'title'),'Nueva',stamp,p_key,p_digest);
 RETURN jsonb_build_object('ok',true);
END;
$$;

CREATE FUNCTION nexo.manager_inquiries(p_token text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; items jsonb; next_id text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL OR length(p_after)>128 THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
 SELECT COALESCE(jsonb_agg(jsonb_build_object('id',q.id,'publicationId',q.publication_id,'status',q.status,
   'createdAt',q.created,'contact',q.body) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
 INTO items FROM (SELECT i.* FROM nexo.inquiries i WHERE i.workspace_id=a.workspace_id AND i.core_request_key IS NOT NULL
 AND i.id COLLATE "C">p_after COLLATE "C" ORDER BY i.id COLLATE "C" LIMIT p_limit+1) q;
 IF jsonb_array_length(items)>p_limit THEN next_id:=items->(p_limit-1)->>'id'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',next_id);
END;
$$;

REVOKE ALL ON FUNCTION nexo.manage_listing(text,text,bigint,bigint,jsonb),nexo.manager_listing(text,text),
 nexo.public_catalog(text,text,integer,jsonb),nexo.capture_inquiry(text,text,text,jsonb),nexo.manager_inquiries(text,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.manage_listing(text,text,bigint,bigint,jsonb),nexo.manager_listing(text,text),
 nexo.manager_inquiries(text,text,integer) TO nexo_client_writer;
-- A separate public-only role, not granted to external users.
CREATE ROLE nexo_market_public NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT USAGE ON SCHEMA nexo TO nexo_market_public;
GRANT EXECUTE ON FUNCTION nexo.public_catalog(text,text,integer,jsonb),nexo.capture_inquiry(text,text,text,jsonb) TO nexo_market_public;

CREATE OR REPLACE FUNCTION nexo.edit_property(p_token_hash text,p_id text,p_revision bigint,p_patch jsonb)
RETURNS TABLE(item jsonb,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off
AS $$
DECLARE
    actor record;
    prop nexo.records%ROWTYPE;
    patch_key text;
    patch_value jsonb;
    limit_chars integer;
    stamp text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT r.* INTO prop FROM nexo.records r
        WHERE r.id=p_id AND r.kind='properties' AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role <> 'admin' AND NOT COALESCE(
        jsonb_typeof(prop.body->'advisorIds')='array' AND (prop.body->'advisorIds') ? actor.user_id,false))
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF p_patch IS NOT NULL THEN
        IF actor.user_role <> 'admin' AND NOT EXISTS (
            SELECT 1 FROM nexo.users u WHERE u.id=actor.user_id
                AND u.workspace_id=actor.workspace_id AND u.workspace_kind='independent')
        THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
        IF p_revision IS NULL OR p_revision < 1 OR jsonb_typeof(p_patch)<>'object' OR p_patch='{}'::jsonb
        THEN RAISE EXCEPTION 'Invalid patch' USING ERRCODE='NX400'; END IF;
        IF prop.revision <> p_revision THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='NX409'; END IF;
        -- Until the marketplace writer is ported, do not change any record with
        -- a publication snapshot (including drafts and paused listings).
        IF EXISTS (SELECT 1 FROM nexo.publications p WHERE p.property_id=prop.id AND p.workspace_id=actor.workspace_id AND (NOT p.core_reviewed OR p.status<>'paused'))
        THEN RAISE EXCEPTION 'Publication exists' USING ERRCODE='NX409'; END IF;
        FOR patch_key,patch_value IN SELECT key,value FROM jsonb_each(p_patch) LOOP
            limit_chars := CASE patch_key WHEN 'title' THEN 180 WHEN 'zone' THEN 180
                WHEN 'code' THEN 120 WHEN 'address' THEN 500 WHEN 'description' THEN 6000
                WHEN 'notes' THEN 4000 ELSE NULL END;
            IF limit_chars IS NOT NULL THEN
                IF jsonb_typeof(patch_value)<>'string' OR length(patch_value#>>'{}')>limit_chars
                   OR (patch_key IN ('title','zone') AND btrim(patch_value#>>'{}')='')
                THEN RAISE EXCEPTION 'Invalid text' USING ERRCODE='NX400'; END IF;
            ELSIF patch_key IN ('price','area','bedrooms','bathrooms','parking') THEN
                IF jsonb_typeof(patch_value)<>'number' THEN
                    RAISE EXCEPTION 'Invalid number' USING ERRCODE='NX400';
                END IF;
                IF (patch_value#>>'{}')::numeric < 0 OR (patch_value#>>'{}')::numeric > 1000000000000
                   OR (patch_key IN ('bedrooms','bathrooms','parking') AND
                     ((patch_value#>>'{}')::numeric > 30 OR trunc((patch_value#>>'{}')::numeric)<>(patch_value#>>'{}')::numeric))
                THEN RAISE EXCEPTION 'Invalid number' USING ERRCODE='NX400'; END IF;
            ELSIF patch_key='operation' AND patch_value IN ('"Venta"'::jsonb,'"Alquiler"'::jsonb) THEN NULL;
            ELSIF patch_key='currency' AND patch_value IN ('"USD"'::jsonb,'"BOB"'::jsonb) THEN NULL;
            ELSIF patch_key='type' AND patch_value IN ('"Departamento"'::jsonb,'"Casa"'::jsonb,'"Terreno"'::jsonb,'"Oficina"'::jsonb,'"Local comercial"'::jsonb) THEN NULL;
            ELSIF patch_key='status' AND patch_value IN ('"Disponible"'::jsonb,'"Reservado"'::jsonb,'"Vendido"'::jsonb,'"Alquilado"'::jsonb,'"Pausado"'::jsonb) THEN NULL;
            ELSE RAISE EXCEPTION 'Invalid field' USING ERRCODE='NX400';
            END IF;
        END LOOP;
        stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
        PERFORM set_config('nexo.user_id',actor.user_id,true);
        UPDATE nexo.records r SET body=r.body || p_patch || jsonb_build_object('updatedAt',stamp),
            updated=stamp,revision=r.revision+1
            WHERE r.id=prop.id AND r.workspace_id=actor.workspace_id RETURNING r.* INTO prop;
    END IF;
    RETURN QUERY SELECT prop.body || jsonb_build_object('workspaceId',actor.workspace_id),prop.revision;
END;
$$;
