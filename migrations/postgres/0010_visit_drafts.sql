-- Laboratory only; trusted table owner with BYPASSRLS.
CREATE TABLE nexo.visit_creation_requests (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    actor_id text NOT NULL,
    request_key text NOT NULL CHECK (length(request_key) BETWEEN 16 AND 128),
    payload_hash text NOT NULL CHECK (length(payload_hash)=64),
    record_id text NOT NULL,
    PRIMARY KEY(workspace_id,actor_id,request_key),
    UNIQUE(workspace_id,record_id),
    FOREIGN KEY(workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id),
    FOREIGN KEY(workspace_id,record_id) REFERENCES nexo.records(workspace_id,id)
);
REVOKE ALL ON nexo.visit_creation_requests FROM PUBLIC;

CREATE FUNCTION nexo.validate_visit_fields(p_data jsonb) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE d text;
BEGIN
    IF p_data IS NULL OR jsonb_typeof(p_data)<>'object' OR p_data='{}'::jsonb
       OR p_data - ARRAY['date','transcript'] <> '{}'::jsonb
    THEN RAISE EXCEPTION 'Invalid visit fields' USING ERRCODE='NX400'; END IF;
    IF p_data ? 'date' THEN
        d := p_data->>'date';
        IF jsonb_typeof(p_data->'date')<>'string' OR d !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$'
        THEN RAISE EXCEPTION 'Invalid date' USING ERRCODE='NX400'; END IF;
        BEGIN
            PERFORM d::timestamp;
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RAISE EXCEPTION 'Invalid date' USING ERRCODE='NX400';
        END;
    END IF;
    IF p_data ? 'transcript' AND (jsonb_typeof(p_data->'transcript')<>'string'
        OR length(p_data->>'transcript')>10000)
    THEN RAISE EXCEPTION 'Invalid transcript' USING ERRCODE='NX400'; END IF;
END;
$$;
REVOKE ALL ON FUNCTION nexo.validate_visit_fields(jsonb) FROM PUBLIC;

CREATE FUNCTION nexo.create_visit(p_token_hash text,p_key text,p_data jsonb)
RETURNS TABLE(item jsonb,revision bigint,created boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    previous nexo.visit_creation_requests%ROWTYPE;
    customer nexo.records%ROWTYPE;
    prop nexo.records%ROWTYPE;
    visit nexo.records%ROWTYPE;
    advisor_id text;
    advisor_name text;
    digest text;
    stamp text;
    rid text;
    fields jsonb;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_key IS NULL OR p_key !~ '^[A-Za-z0-9_-]{16,128}$' OR p_data IS NULL
        OR jsonb_typeof(p_data)<>'object' OR NOT (p_data ?& ARRAY['clientId','propertyId','date'])
        OR jsonb_typeof(p_data->'clientId')<>'string' OR jsonb_typeof(p_data->'propertyId')<>'string'
        OR p_data->>'clientId' !~ '^[A-Za-z0-9_-]{1,128}$' OR p_data->>'propertyId' !~ '^[A-Za-z0-9_-]{1,128}$'
    THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
    fields := p_data - ARRAY['clientId','propertyId'];
    PERFORM nexo.validate_visit_fields(fields);
    digest := encode(sha256(convert_to(p_data::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('visit',actor.workspace_id,actor.user_id,p_key)::text,0));
    SELECT q.* INTO previous FROM nexo.visit_creation_requests q WHERE q.workspace_id=actor.workspace_id
        AND q.actor_id=actor.user_id AND q.request_key=p_key;
    IF FOUND THEN
        IF previous.payload_hash<>digest THEN RAISE EXCEPTION 'Request conflict' USING ERRCODE='NX409'; END IF;
        SELECT r.* INTO visit FROM nexo.records r WHERE r.id=previous.record_id AND r.workspace_id=actor.workspace_id AND r.kind='visits';
        IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
        THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
        RETURN QUERY SELECT visit.body,visit.revision,false;
        RETURN;
    END IF;

    -- Lock client before property. Transfers lock the client FOR UPDATE,
    -- and property relationship changes lock the property FOR UPDATE.
    SELECT r.* INTO customer FROM nexo.records r WHERE r.id=p_data->>'clientId'
        AND r.workspace_id=actor.workspace_id AND r.kind='clients' FOR SHARE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND customer.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Invalid client' USING ERRCODE='NX404'; END IF;
    advisor_id := NULLIF(customer.body->>'advisorId','');
    IF advisor_id IS NOT NULL THEN
        SELECT u.name INTO advisor_name FROM nexo.users u WHERE u.id=advisor_id
            AND u.workspace_id=actor.workspace_id AND u.role='advisor' AND u.active=1 FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX409'; END IF;
    END IF;
    SELECT r.* INTO prop FROM nexo.records r WHERE r.id=p_data->>'propertyId'
        AND r.workspace_id=actor.workspace_id AND r.kind='properties' FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid property' USING ERRCODE='NX404'; END IF;
    IF advisor_id IS NOT NULL AND NOT COALESCE(jsonb_typeof(prop.body->'advisorIds')='array'
        AND (prop.body->'advisorIds') ? advisor_id,false)
    THEN RAISE EXCEPTION 'Property assignment required' USING ERRCODE='NX409'; END IF;

    rid := gen_random_uuid()::text;
    stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision)
    VALUES(rid,'visits',jsonb_build_object('transcript','') || p_data || jsonb_build_object(
        'id',rid,'workspaceId',actor.workspace_id,'advisorId',advisor_id,
        'advisor',COALESCE(advisor_name,'Equipo Nexo'),'recordedById',actor.user_id,
        'createdById',actor.user_id,'status','Borrador','sheet',NULL,
        'createdAt',stamp,'updatedAt',stamp),stamp,actor.workspace_id,1)
    RETURNING * INTO visit;
    INSERT INTO nexo.visit_creation_requests(workspace_id,actor_id,request_key,payload_hash,record_id)
        VALUES(actor.workspace_id,actor.user_id,p_key,digest,rid);
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
        VALUES('create_visit_v2',rid,stamp,actor.workspace_id,actor.user_id);
    RETURN QUERY SELECT visit.body,visit.revision,true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.create_visit(text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.create_visit(text,text,jsonb) TO nexo_client_writer;

CREATE FUNCTION nexo.edit_visit(p_token_hash text,p_id text,p_revision bigint,p_patch jsonb)
RETURNS TABLE(item jsonb,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; visit nexo.records%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_id AND r.kind='visits'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF p_patch IS NOT NULL THEN
        IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
        IF visit.revision<>p_revision OR visit.body->>'status' IS DISTINCT FROM 'Borrador'
        THEN RAISE EXCEPTION 'Revision or status conflict' USING ERRCODE='NX409'; END IF;
        -- Imported visits with an existing sheet or transcription attachment require
        -- the later dedicated workflow; do not silently invalidate evidence.
        IF visit.body->>'sheet' IS NOT NULL OR NULLIF(visit.body->>'audioId','') IS NOT NULL
            OR NULLIF(visit.body->>'transcriptionJobId','') IS NOT NULL
        THEN RAISE EXCEPTION 'Existing evidence' USING ERRCODE='NX409'; END IF;
        PERFORM nexo.validate_visit_fields(p_patch);
        stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
        PERFORM set_config('nexo.user_id',actor.user_id,true);
        UPDATE nexo.records r SET body=r.body || p_patch || jsonb_build_object('updatedAt',stamp),
            updated=stamp,revision=r.revision+1 WHERE r.id=visit.id AND r.workspace_id=actor.workspace_id
            RETURNING r.* INTO visit;
    END IF;
    RETURN QUERY SELECT visit.body || jsonb_build_object('workspaceId',actor.workspace_id),visit.revision;
END;
$$;
REVOKE ALL ON FUNCTION nexo.edit_visit(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.edit_visit(text,text,bigint,jsonb) TO nexo_client_writer;

CREATE OR REPLACE FUNCTION nexo.audit_client_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES (CASE WHEN NEW.kind='properties' AND OLD.body->'ownerId' IS DISTINCT FROM NEW.body->'ownerId'
                 THEN 'link_property_owner_v2'
                 WHEN OLD.body->'advisorId' IS DISTINCT FROM NEW.body->'advisorId'
                   OR OLD.body->'advisorIds' IS DISTINCT FROM NEW.body->'advisorIds'
                 THEN 'assign_' || NEW.kind || '_v2'
                 WHEN NEW.kind='properties' THEN 'update_property_v2'
                 WHEN NEW.kind='visits' THEN 'update_visit_v2'
                 ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
