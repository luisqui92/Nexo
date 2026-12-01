-- Laboratory only; apply after 0007 as the trusted owner with BYPASSRLS.
-- One shared database validator for property creation and updates.
CREATE FUNCTION nexo.validate_property_fields(p_patch jsonb) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    patch_key text;
    patch_value jsonb;
    limit_chars integer;
BEGIN
    IF p_patch IS NULL OR jsonb_typeof(p_patch)<>'object' OR p_patch='{}'::jsonb THEN
        RAISE EXCEPTION 'Invalid fields' USING ERRCODE='NX400';
    END IF;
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

END;
$$;
REVOKE ALL ON FUNCTION nexo.validate_property_fields(jsonb) FROM PUBLIC;

CREATE OR REPLACE FUNCTION nexo.edit_property(p_token_hash text,p_id text,p_revision bigint,p_patch jsonb)
RETURNS TABLE(item jsonb,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off
AS $$
DECLARE
    actor record;
    prop nexo.records%ROWTYPE;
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
        IF EXISTS (SELECT 1 FROM nexo.publications p WHERE p.property_id=prop.id AND p.workspace_id=actor.workspace_id)
        THEN RAISE EXCEPTION 'Publication exists' USING ERRCODE='NX409'; END IF;
        PERFORM nexo.validate_property_fields(p_patch);
        stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
        PERFORM set_config('nexo.user_id',actor.user_id,true);
        UPDATE nexo.records r SET body=r.body || p_patch || jsonb_build_object('updatedAt',stamp),
            updated=stamp,revision=r.revision+1
            WHERE r.id=prop.id AND r.workspace_id=actor.workspace_id RETURNING r.* INTO prop;
    END IF;
    RETURN QUERY SELECT prop.body || jsonb_build_object('workspaceId',actor.workspace_id),prop.revision;
END;
$$;


-- Only the trusted creation function accesses this ledger.
CREATE TABLE nexo.property_creation_requests (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    actor_id text NOT NULL,
    request_key text NOT NULL CHECK (length(request_key) BETWEEN 16 AND 128),
    payload_hash text NOT NULL CHECK (length(payload_hash)=64),
    record_id text NOT NULL,
    PRIMARY KEY (workspace_id,actor_id,request_key),
    UNIQUE (workspace_id,record_id),
    FOREIGN KEY (workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id),
    FOREIGN KEY (workspace_id,record_id) REFERENCES nexo.records(workspace_id,id)
);
REVOKE ALL ON nexo.property_creation_requests FROM PUBLIC;

CREATE FUNCTION nexo.create_property(p_token_hash text,p_key text,p_data jsonb)
RETURNS TABLE(item jsonb,revision bigint,created boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    previous nexo.property_creation_requests%ROWTYPE;
    prop nexo.records%ROWTYPE;
    owner_row nexo.records%ROWTYPE;
    owner_id text;
    advisors jsonb;
    advisor_id text;
    digest text;
    fields jsonb;
    stamp text;
    rid text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF actor.user_role <> 'admin' AND NOT EXISTS (
        SELECT 1 FROM nexo.users u WHERE u.id=actor.user_id AND u.workspace_id=actor.workspace_id AND u.workspace_kind='independent')
    THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
    IF p_key IS NULL OR p_key !~ '^[A-Za-z0-9_-]{16,128}$' OR p_data IS NULL
        OR jsonb_typeof(p_data)<>'object' OR NOT (p_data ?& ARRAY['title','zone','operation','currency','type','status','price'])
    THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
    fields := p_data - ARRAY['ownerId','advisorIds'];
    PERFORM nexo.validate_property_fields(fields);
    IF p_data ? 'ownerId' AND jsonb_typeof(p_data->'ownerId') NOT IN ('null','string') THEN
        RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400';
    END IF;
    owner_id := p_data->>'ownerId';
    IF owner_id IS NOT NULL AND owner_id !~ '^[A-Za-z0-9_-]{1,128}$' THEN
        RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400';
    END IF;
    IF actor.user_role='admin' THEN
        advisors := COALESCE(p_data->'advisorIds','[]'::jsonb);
    ELSE
        advisors := jsonb_build_array(actor.user_id);
        IF p_data ? 'advisorIds' AND p_data->'advisorIds' <> advisors THEN
            RAISE EXCEPTION 'Forbidden assignment' USING ERRCODE='NX403';
        END IF;
    END IF;
    IF jsonb_typeof(advisors)<>'array' THEN RAISE EXCEPTION 'Invalid advisors' USING ERRCODE='NX400'; END IF;
    IF jsonb_array_length(advisors)>100 OR EXISTS (
        SELECT 1 FROM jsonb_array_elements(advisors) v WHERE jsonb_typeof(v)<>'string')
    THEN RAISE EXCEPTION 'Invalid advisors' USING ERRCODE='NX400'; END IF;
    SELECT COALESCE(jsonb_agg(v ORDER BY v),'[]'::jsonb) INTO advisors
        FROM (SELECT DISTINCT value AS v FROM jsonb_array_elements(advisors)) s;
    digest := encode(sha256(convert_to((fields || jsonb_build_object('ownerId',owner_id,'advisorIds',advisors))::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('property',actor.workspace_id,actor.user_id,p_key)::text,0));
    SELECT q.* INTO previous FROM nexo.property_creation_requests q
        WHERE q.workspace_id=actor.workspace_id AND q.actor_id=actor.user_id AND q.request_key=p_key;
    IF FOUND THEN
        IF previous.payload_hash<>digest THEN RAISE EXCEPTION 'Request conflict' USING ERRCODE='NX409'; END IF;
        SELECT r.* INTO prop FROM nexo.records r WHERE r.id=previous.record_id AND r.workspace_id=actor.workspace_id AND r.kind='properties';
        IF NOT FOUND OR (actor.user_role<>'admin' AND NOT COALESCE((prop.body->'advisorIds') ? actor.user_id,false))
        THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
        RETURN QUERY SELECT prop.body,prop.revision,false;
        RETURN;
    END IF;
    -- Lock referenced client before any future property/history changes.
    IF owner_id IS NOT NULL THEN
        SELECT r.* INTO owner_row FROM nexo.records r WHERE r.id=owner_id AND r.kind='clients'
            AND r.workspace_id=actor.workspace_id FOR SHARE;
        IF NOT FOUND OR owner_row.body->>'role' IS DISTINCT FROM 'Propietario'
            OR (actor.user_role<>'admin' AND owner_row.body->>'advisorId' IS DISTINCT FROM actor.user_id)
        THEN RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400'; END IF;
    END IF;
    FOR advisor_id IN SELECT jsonb_array_elements_text(advisors) LOOP
        PERFORM 1 FROM nexo.users u WHERE u.id=advisor_id AND u.workspace_id=actor.workspace_id
            AND u.role='advisor' AND u.active=1 FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX400'; END IF;
    END LOOP;
    rid := gen_random_uuid()::text;
    stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision)
    VALUES (rid,'properties',fields || jsonb_build_object('id',rid,'workspaceId',actor.workspace_id,
        'createdById',actor.user_id,'ownerId',owner_id,'advisorIds',advisors,'features','[]'::jsonb,
        'createdAt',stamp,'updatedAt',stamp),stamp,actor.workspace_id,1)
    RETURNING * INTO prop;
    INSERT INTO nexo.property_creation_requests(workspace_id,actor_id,request_key,payload_hash,record_id)
        VALUES (actor.workspace_id,actor.user_id,p_key,digest,rid);
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
        VALUES ('create_property_v2',rid,stamp,actor.workspace_id,actor.user_id);
    RETURN QUERY SELECT prop.body,prop.revision,true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.create_property(text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.create_property(text,text,jsonb) TO nexo_client_writer;
