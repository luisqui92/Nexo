-- Laboratory only. Apply after 0010 as trusted table owner with BYPASSRLS.
CREATE FUNCTION nexo.validate_visit_sheet(p_sheet jsonb) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE k text; v jsonb; d text;
BEGIN
    IF p_sheet IS NULL OR jsonb_typeof(p_sheet)<>'object' OR p_sheet='{}'::jsonb
       OR p_sheet - ARRAY['summary','needs','zones','likes','objections','questions','agreements','budget','offer','currency','interest','nextStep','followUp'] <> '{}'::jsonb
    THEN RAISE EXCEPTION 'Invalid sheet' USING ERRCODE='NX400'; END IF;
    FOR k,v IN SELECT key,value FROM jsonb_each(p_sheet) LOOP
        IF k IN ('needs','zones','likes','objections','questions','agreements') THEN
            IF jsonb_typeof(v)<>'array' THEN RAISE EXCEPTION 'Invalid list' USING ERRCODE='NX400'; END IF;
            IF jsonb_array_length(v)>30 OR EXISTS (SELECT 1 FROM jsonb_array_elements(v) e
                WHERE jsonb_typeof(e)<>'string' OR length(e#>>'{}')>1000)
            THEN RAISE EXCEPTION 'Invalid list' USING ERRCODE='NX400'; END IF;
        ELSIF k IN ('budget','offer') THEN
            IF v='null'::jsonb THEN CONTINUE; END IF;
            IF jsonb_typeof(v)<>'number' THEN RAISE EXCEPTION 'Invalid amount' USING ERRCODE='NX400'; END IF;
            IF (v#>>'{}')::numeric <= 0 OR (v#>>'{}')::numeric>1000000000000
            THEN RAISE EXCEPTION 'Invalid amount' USING ERRCODE='NX400'; END IF;
        ELSIF k='currency' THEN
            IF v NOT IN ('null'::jsonb,'"USD"'::jsonb,'"BOB"'::jsonb)
            THEN RAISE EXCEPTION 'Invalid currency' USING ERRCODE='NX400'; END IF;
        ELSIF k='interest' THEN
            IF v NOT IN ('null'::jsonb,'"Alto"'::jsonb,'"Medio"'::jsonb,'"Bajo"'::jsonb)
            THEN RAISE EXCEPTION 'Invalid interest' USING ERRCODE='NX400'; END IF;
        ELSIF k='followUp' THEN
            IF v='null'::jsonb THEN CONTINUE; END IF;
            d:=v#>>'{}';
            IF jsonb_typeof(v)<>'string' OR d !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
            THEN RAISE EXCEPTION 'Invalid date' USING ERRCODE='NX400'; END IF;
            BEGIN
                PERFORM d::date;
            EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
                RAISE EXCEPTION 'Invalid date' USING ERRCODE='NX400';
            END;
        ELSE
            IF v<>'null'::jsonb AND (jsonb_typeof(v)<>'string' OR length(v#>>'{}')>2000)
            THEN RAISE EXCEPTION 'Invalid text' USING ERRCODE='NX400'; END IF;
        END IF;
    END LOOP;
END;
$$;
REVOKE ALL ON FUNCTION nexo.validate_visit_sheet(jsonb) FROM PUBLIC;

-- Protect confirmed evidence even if a future privileged writer forgets to check.
-- Responsibility and timestamps may still change via the transfer workflow.
CREATE FUNCTION nexo.guard_confirmed_visit() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF OLD.kind='visits' AND OLD.body->>'status'='Confirmada' THEN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Confirmed visit' USING ERRCODE='42501'; END IF;
        IF NEW.id<>OLD.id OR NEW.kind<>OLD.kind OR NEW.workspace_id<>OLD.workspace_id
            OR (NEW.body-ARRAY['advisorId','updatedAt']) IS DISTINCT FROM (OLD.body-ARRAY['advisorId','updatedAt'])
        THEN RAISE EXCEPTION 'Confirmed visit evidence' USING ERRCODE='42501'; END IF;
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_confirmed_visit BEFORE UPDATE OR DELETE ON nexo.records
FOR EACH ROW EXECUTE FUNCTION nexo.guard_confirmed_visit();

CREATE FUNCTION nexo.confirm_visit(p_token_hash text,p_id text,p_revision bigint,p_sheet jsonb,p_update_client boolean,p_followup boolean)
RETURNS TABLE(item jsonb,revision bigint,client_updated boolean,event_id text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    visit nexo.records%ROWTYPE;
    customer nexo.records%ROWTYPE;
    prop nexo.records%ROWTYPE;
    client_id text;
    property_id text;
    advisor_id text;
    stamp text;
    changed boolean := false;
    new_event text;
    preferences jsonb;
    merged jsonb;
    field text;
    follow_date text;
    next_step text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision<1 OR p_update_client IS NULL OR p_followup IS NULL
    THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE='NX400'; END IF;
    PERFORM nexo.validate_visit_sheet(p_sheet);

    -- Read immutable references first; acquire client lock before visit lock,
    -- matching transfer_client. Recheck all facts after locks are acquired.
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_id AND r.kind='visits'
        AND r.workspace_id=actor.workspace_id;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    client_id:=visit.body->>'clientId'; property_id:=visit.body->>'propertyId';
    SELECT r.* INTO customer FROM nexo.records r WHERE r.id=client_id AND r.kind='clients'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid client link' USING ERRCODE='NX409'; END IF;
    SELECT r.* INTO visit FROM nexo.records r WHERE r.id=p_id AND r.kind='visits'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND visit.body->>'advisorId' IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF visit.revision<>p_revision OR visit.body->>'status' IS DISTINCT FROM 'Borrador'
       OR visit.body->>'clientId' IS DISTINCT FROM client_id OR visit.body->>'propertyId' IS DISTINCT FROM property_id
    THEN RAISE EXCEPTION 'Revision or status conflict' USING ERRCODE='NX409'; END IF;
    IF NULLIF(visit.body->>'audioId','') IS NOT NULL OR NULLIF(visit.body->>'transcriptionJobId','') IS NOT NULL
    THEN RAISE EXCEPTION 'Evidence workflow not migrated' USING ERRCODE='NX409'; END IF;
    advisor_id:=NULLIF(customer.body->>'advisorId','');
    IF advisor_id IS DISTINCT FROM NULLIF(visit.body->>'advisorId','')
        OR (actor.user_role<>'admin' AND advisor_id IS DISTINCT FROM actor.user_id)
    THEN RAISE EXCEPTION 'Invalid responsibility' USING ERRCODE='NX409'; END IF;
    SELECT r.* INTO prop FROM nexo.records r WHERE r.id=property_id AND r.kind='properties'
        AND r.workspace_id=actor.workspace_id FOR SHARE;
    IF NOT FOUND OR (advisor_id IS NOT NULL AND NOT COALESCE(jsonb_typeof(prop.body->'advisorIds')='array'
        AND (prop.body->'advisorIds') ? advisor_id,false))
    THEN RAISE EXCEPTION 'Invalid property link' USING ERRCODE='NX409'; END IF;

    next_step:=NULLIF(btrim(p_sheet->>'nextStep'),'');
    follow_date:=p_sheet->>'followUp';
    IF p_followup AND (next_step IS NULL OR follow_date IS NULL)
    THEN RAISE EXCEPTION 'Follow-up requires date and title' USING ERRCODE='NX400'; END IF;
    stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    PERFORM set_config('nexo.user_id',actor.user_id,true);

    IF p_update_client THEN
        preferences:='{}'::jsonb;
        FOREACH field IN ARRAY ARRAY['needs','zones'] LOOP
            IF jsonb_typeof(COALESCE(customer.body->field,'[]'::jsonb))<>'array'
            THEN RAISE EXCEPTION 'Invalid existing preferences' USING ERRCODE='NX409'; END IF;
            SELECT COALESCE(jsonb_agg(value ORDER BY first_pos),'[]'::jsonb) INTO merged
                FROM (SELECT value,min(ord) AS first_pos FROM jsonb_array_elements(
                    COALESCE(customer.body->field,'[]'::jsonb)||COALESCE(p_sheet->field,'[]'::jsonb))
                    WITH ORDINALITY AS a(value,ord) GROUP BY value) s;
            IF jsonb_array_length(merged)>100 OR EXISTS (SELECT 1 FROM jsonb_array_elements(merged) e WHERE jsonb_typeof(e)<>'string')
            THEN RAISE EXCEPTION 'Invalid merged preferences' USING ERRCODE='NX409'; END IF;
            preferences:=preferences||jsonb_build_object(field,merged);
        END LOOP;
        -- Do not attach a new budget to an old, potentially different currency.
        IF p_sheet->>'budget' IS NOT NULL THEN
            IF p_sheet->>'currency' IS NULL THEN RAISE EXCEPTION 'Budget requires currency' USING ERRCODE='NX400'; END IF;
            preferences:=preferences||jsonb_build_object('budget',p_sheet->'budget','currency',p_sheet->'currency');
        END IF;
        IF customer.body||preferences IS DISTINCT FROM customer.body THEN
            UPDATE nexo.records r SET body=r.body||preferences||jsonb_build_object('updatedAt',stamp),
                updated=stamp,revision=r.revision+1 WHERE r.id=customer.id AND r.workspace_id=actor.workspace_id;
            changed:=true;
        END IF;
    END IF;
    IF p_followup THEN
        new_event:=gen_random_uuid()::text;
        INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision)
        VALUES(new_event,'events',jsonb_build_object('id',new_event,'workspaceId',actor.workspace_id,
            'title',next_step,'date',follow_date||'T09:00','type','Seguimiento','status','Pendiente',
            'clientId',client_id,'propertyId',property_id,'visitId',p_id,'advisorId',advisor_id,
            'createdById',actor.user_id,'notes','Desde hoja de visita','createdAt',stamp,'updatedAt',stamp),
            stamp,actor.workspace_id,1);
        INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
            VALUES('create_followup_v2',new_event,stamp,actor.workspace_id,actor.user_id);
    END IF;
    UPDATE nexo.records r SET body=r.body||jsonb_build_object('sheet',p_sheet,'status','Confirmada',
        'confirmedAt',stamp,'confirmedById',actor.user_id,'updatedAt',stamp),
        updated=stamp,revision=r.revision+1 WHERE r.id=p_id AND r.workspace_id=actor.workspace_id
        RETURNING r.* INTO visit;
    RETURN QUERY SELECT visit.body||jsonb_build_object('workspaceId',actor.workspace_id),visit.revision,changed,new_event;
END;
$$;
REVOKE ALL ON FUNCTION nexo.confirm_visit(text,text,bigint,jsonb,boolean,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.confirm_visit(text,text,bigint,jsonb,boolean,boolean) TO nexo_client_writer;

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
                 ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
