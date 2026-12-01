-- Laboratory only; apply after 0012 with the trusted owner.
CREATE TABLE nexo.event_creation_requests (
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
REVOKE ALL ON nexo.event_creation_requests FROM PUBLIC;



CREATE FUNCTION nexo.validate_event_fields(p_data jsonb) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF p_data IS NULL OR jsonb_typeof(p_data)<>'object' OR p_data='{}'::jsonb
       OR p_data - ARRAY['title','date','type','status','notes'] <> '{}'::jsonb
    THEN RAISE EXCEPTION 'Invalid fields' USING ERRCODE='NX400'; END IF;
    IF p_data ? 'title' AND (jsonb_typeof(p_data->'title')<>'string'
       OR length(btrim(p_data->>'title')) NOT BETWEEN 1 AND 2000)
    THEN RAISE EXCEPTION 'Invalid title' USING ERRCODE='NX400'; END IF;
    IF p_data ? 'date' THEN PERFORM nexo.validate_visit_fields(jsonb_build_object('date',p_data->'date')); END IF;
    IF p_data ? 'type' AND p_data->'type' NOT IN ('"Visita"'::jsonb,'"Seguimiento"'::jsonb,'"Llamada"'::jsonb,'"Documentación"'::jsonb,'"Otro"'::jsonb)
    THEN RAISE EXCEPTION 'Invalid type' USING ERRCODE='NX400'; END IF;
    IF p_data ? 'status' AND p_data->'status' NOT IN ('"Pendiente"'::jsonb,'"Completada"'::jsonb,'"Cancelada"'::jsonb)
    THEN RAISE EXCEPTION 'Invalid status' USING ERRCODE='NX400'; END IF;
    IF p_data ? 'notes' AND (jsonb_typeof(p_data->'notes')<>'string' OR length(p_data->>'notes')>4000)
    THEN RAISE EXCEPTION 'Invalid notes' USING ERRCODE='NX400'; END IF;
END;
$$;
REVOKE ALL ON FUNCTION nexo.validate_event_fields(jsonb) FROM PUBLIC;

CREATE FUNCTION nexo.create_event(p_token_hash text,p_key text,p_data jsonb)
RETURNS TABLE(item jsonb,revision bigint,created boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    previous nexo.event_creation_requests%ROWTYPE;
    customer nexo.records%ROWTYPE;
    prop nexo.records%ROWTYPE;
    op nexo.records%ROWTYPE;
    advisor_id text;
    digest text;
    stamp text;
    rid text;
    fields jsonb;
    link_key text;
    client_id text;
    property_id text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_key IS NULL OR p_key !~ '^[A-Za-z0-9_-]{16,128}$' OR p_data IS NULL
        OR jsonb_typeof(p_data)<>'object' OR NOT (p_data ?& ARRAY['title','date','type','status'])
    THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
    FOREACH link_key IN ARRAY ARRAY['clientId','propertyId','advisorId'] LOOP
        IF p_data ? link_key AND p_data->link_key<>'null'::jsonb AND
           (jsonb_typeof(p_data->link_key)<>'string' OR p_data->>link_key !~ '^[A-Za-z0-9_-]{1,128}$')
        THEN RAISE EXCEPTION 'Invalid reference' USING ERRCODE='NX400'; END IF;
    END LOOP;
    fields := p_data - ARRAY['clientId','propertyId','advisorId'];
    PERFORM nexo.validate_event_fields(fields);
    digest := encode(sha256(convert_to(p_data::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array('event',actor.workspace_id,actor.user_id,p_key)::text,0));
    SELECT q.* INTO previous FROM nexo.event_creation_requests q WHERE q.workspace_id=actor.workspace_id
        AND q.actor_id=actor.user_id AND q.request_key=p_key;
    IF FOUND THEN
        IF previous.payload_hash<>digest THEN RAISE EXCEPTION 'Request conflict' USING ERRCODE='NX409'; END IF;
        SELECT r.* INTO op FROM nexo.records r WHERE r.id=previous.record_id AND r.workspace_id=actor.workspace_id AND r.kind='events';
        IF NOT FOUND OR (actor.user_role<>'admin' AND op.body->>'advisorId' IS DISTINCT FROM actor.user_id)
        THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
        RETURN QUERY SELECT op.body,op.revision,false;
        RETURN;
    END IF;

    -- Match the transfer workflow: lock linked client before property.
    client_id := p_data->>'clientId'; property_id := p_data->>'propertyId';
    IF client_id IS NOT NULL THEN
        SELECT r.* INTO customer FROM nexo.records r WHERE r.id=client_id
            AND r.workspace_id=actor.workspace_id AND r.kind='clients' FOR SHARE;
        IF NOT FOUND OR (actor.user_role<>'admin' AND customer.body->>'advisorId' IS DISTINCT FROM actor.user_id)
        THEN RAISE EXCEPTION 'Invalid client' USING ERRCODE='NX404'; END IF;
        advisor_id := NULLIF(customer.body->>'advisorId','');
        IF p_data ? 'advisorId' AND p_data->>'advisorId' IS DISTINCT FROM advisor_id
        THEN RAISE EXCEPTION 'Responsible must match client' USING ERRCODE='NX409'; END IF;
    ELSIF actor.user_role='advisor' THEN
        advisor_id:=actor.user_id;
        IF p_data ? 'advisorId' AND p_data->>'advisorId' IS DISTINCT FROM advisor_id
        THEN RAISE EXCEPTION 'Forbidden assignment' USING ERRCODE='NX403'; END IF;
    ELSE
        advisor_id:=p_data->>'advisorId';
    END IF;
    IF advisor_id IS NOT NULL THEN
        PERFORM 1 FROM nexo.users u WHERE u.id=advisor_id
            AND u.workspace_id=actor.workspace_id AND u.role='advisor' AND u.active=1 FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX409'; END IF;
    END IF;
    IF property_id IS NOT NULL THEN
        SELECT r.* INTO prop FROM nexo.records r WHERE r.id=property_id
            AND r.workspace_id=actor.workspace_id AND r.kind='properties' FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid property' USING ERRCODE='NX404'; END IF;
        IF advisor_id IS NOT NULL AND NOT COALESCE(jsonb_typeof(prop.body->'advisorIds')='array'
            AND (prop.body->'advisorIds') ? advisor_id,false)
        THEN RAISE EXCEPTION 'Property assignment required' USING ERRCODE='NX409'; END IF;
    END IF;

    rid := gen_random_uuid()::text;
    stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision)
    VALUES(rid,'events',jsonb_build_object('notes','','clientId',client_id,'propertyId',property_id) || p_data || jsonb_build_object(
        'id',rid,'workspaceId',actor.workspace_id,'advisorId',advisor_id,
        'createdById',actor.user_id,
        'createdAt',stamp,'updatedAt',stamp),stamp,actor.workspace_id,1)
    RETURNING * INTO op;
    INSERT INTO nexo.event_creation_requests(workspace_id,actor_id,request_key,payload_hash,record_id)
        VALUES(actor.workspace_id,actor.user_id,p_key,digest,rid);
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
        VALUES('create_event_v2',rid,stamp,actor.workspace_id,actor.user_id);
    RETURN QUERY SELECT op.body,op.revision,true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.create_event(text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.create_event(text,text,jsonb) TO nexo_client_writer;



CREATE FUNCTION nexo.edit_event(p_token_hash text,p_id text,p_revision bigint,p_patch jsonb)
RETURNS TABLE(item jsonb,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE actor record; op nexo.records%ROWTYPE; stamp text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    SELECT r.* INTO op FROM nexo.records r WHERE r.id=p_id AND r.kind='events'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND op.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF p_patch IS NOT NULL THEN
        IF p_revision IS NULL OR p_revision<1 THEN RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400'; END IF;
        IF op.revision<>p_revision
        THEN RAISE EXCEPTION 'Revision or status conflict' USING ERRCODE='NX409'; END IF;
        PERFORM nexo.validate_event_fields(p_patch);
        stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
        PERFORM set_config('nexo.user_id',actor.user_id,true);
        UPDATE nexo.records r SET body=r.body || p_patch || jsonb_build_object('updatedAt',stamp),
            updated=stamp,revision=r.revision+1 WHERE r.id=op.id AND r.workspace_id=actor.workspace_id
            RETURNING r.* INTO op;
    END IF;
    RETURN QUERY SELECT op.body || jsonb_build_object('workspaceId',actor.workspace_id),op.revision;
END;
$$;
REVOKE ALL ON FUNCTION nexo.edit_event(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.edit_event(text,text,bigint,jsonb) TO nexo_client_writer;



CREATE OR REPLACE FUNCTION nexo.audit_client_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES (CASE WHEN NEW.kind='visits' AND OLD.body->>'status'='Borrador' AND NEW.body->>'status'='Confirmada'
                 THEN 'confirm_visit_v2'
                 WHEN NEW.kind='properties' AND OLD.body->'ownerId' IS DISTINCT FROM NEW.body->'ownerId'
                 THEN 'link_property_owner_v2'
                 WHEN OLD.body->'advisorId' IS DISTINCT FROM NEW.body->'advisorId'
                   OR OLD.body->'advisorIds' IS DISTINCT FROM NEW.body->'advisorIds'
                 THEN 'assign_' || NEW.kind || '_v2'
                 WHEN NEW.kind='properties' THEN 'update_property_v2'
                 WHEN NEW.kind='visits' THEN 'update_visit_v2'
                 WHEN NEW.kind='operations' AND OLD.body->'stage' IS DISTINCT FROM NEW.body->'stage' THEN 'stage_operation_v2'
                 WHEN NEW.kind='operations' THEN 'update_operation_v2'
                 WHEN NEW.kind='events' AND OLD.body->'status' IS DISTINCT FROM NEW.body->'status' THEN 'status_event_v2'
                 WHEN NEW.kind='events' THEN 'update_event_v2'
                 ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;


