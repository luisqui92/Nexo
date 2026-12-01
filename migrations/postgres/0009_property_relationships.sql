-- Laboratory only; same trusted table owner as previous migrations.
CREATE INDEX records_property_link ON nexo.records(workspace_id,kind,(body->>'propertyId'),id);

CREATE FUNCTION nexo.update_property_relationships(p_token_hash text,p_id text,p_revision bigint,p_changes jsonb)
RETURNS TABLE(item jsonb,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog SET row_security=off AS $$
DECLARE
    actor record;
    prop nexo.records%ROWTYPE;
    owner_row nexo.records%ROWTYPE;
    owner_id text;
    advisors jsonb;
    advisor_id text;
    changes jsonb := '{}'::jsonb;
    stamp text;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF p_revision IS NULL OR p_revision < 1 OR p_changes IS NULL
        OR jsonb_typeof(p_changes)<>'object' OR p_changes='{}'::jsonb
        OR p_changes - ARRAY['ownerId','advisorIds'] <> '{}'::jsonb
    THEN RAISE EXCEPTION 'Invalid fields' USING ERRCODE='NX400'; END IF;
    IF actor.user_role<>'admin' AND (
        p_changes ? 'advisorIds' OR NOT EXISTS (
            SELECT 1 FROM nexo.users u WHERE u.id=actor.user_id
                AND u.workspace_id=actor.workspace_id AND u.workspace_kind='independent'))
    THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;

    -- Client lock first, then property lock: coordinate with transfer_client.
    IF p_changes ? 'ownerId' THEN
        IF jsonb_typeof(p_changes->'ownerId') NOT IN ('null','string') THEN
            RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400';
        END IF;
        owner_id := p_changes->>'ownerId';
        IF owner_id IS NOT NULL THEN
            IF owner_id !~ '^[A-Za-z0-9_-]{1,128}$' THEN
                RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400';
            END IF;
            SELECT r.* INTO owner_row FROM nexo.records r WHERE r.id=owner_id AND r.kind='clients'
                AND r.workspace_id=actor.workspace_id FOR SHARE;
            IF NOT FOUND OR owner_row.body->>'role' IS DISTINCT FROM 'Propietario'
                OR (actor.user_role<>'admin' AND owner_row.body->>'advisorId' IS DISTINCT FROM actor.user_id)
            THEN RAISE EXCEPTION 'Invalid owner' USING ERRCODE='NX400'; END IF;
        END IF;
        changes := changes || jsonb_build_object('ownerId',owner_id);
    END IF;
    IF p_changes ? 'advisorIds' THEN
        advisors := p_changes->'advisorIds';
        IF jsonb_typeof(advisors)<>'array' THEN RAISE EXCEPTION 'Invalid advisors' USING ERRCODE='NX400'; END IF;
        IF jsonb_array_length(advisors)>100 OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(advisors) AS v WHERE jsonb_typeof(v)<>'string')
        THEN RAISE EXCEPTION 'Invalid advisors' USING ERRCODE='NX400'; END IF;
        SELECT COALESCE(jsonb_agg(v ORDER BY v),'[]'::jsonb) INTO advisors
            FROM (SELECT DISTINCT value AS v FROM jsonb_array_elements(advisors)) s;
        FOR advisor_id IN SELECT jsonb_array_elements_text(advisors) LOOP
            PERFORM 1 FROM nexo.users u WHERE u.id=advisor_id AND u.workspace_id=actor.workspace_id
                AND u.role='advisor' AND u.active=1 FOR SHARE;
            IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX400'; END IF;
        END LOOP;
        changes := changes || jsonb_build_object('advisorIds',advisors);
    END IF;

    SELECT r.* INTO prop FROM nexo.records r WHERE r.id=p_id AND r.kind='properties'
        AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND OR (actor.user_role<>'admin' AND NOT COALESCE(
        jsonb_typeof(prop.body->'advisorIds')='array' AND (prop.body->'advisorIds') ? actor.user_id,false))
    THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF prop.revision<>p_revision THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='NX409'; END IF;
    IF EXISTS (SELECT 1 FROM nexo.publications p WHERE p.property_id=prop.id AND p.workspace_id=actor.workspace_id)
    THEN RAISE EXCEPTION 'Publication exists' USING ERRCODE='NX409'; END IF;

    -- Future history writers must lock the property before inserting or moving a link.
    IF p_changes ? 'advisorIds' AND EXISTS (
        SELECT 1 FROM nexo.records r WHERE r.workspace_id=actor.workspace_id
            AND r.kind IN ('visits','operations','events') AND r.body->>'propertyId'=p_id
            AND NULLIF(r.body->>'advisorId','') IS NOT NULL
            AND NOT (advisors ? (r.body->>'advisorId')))
    THEN RAISE EXCEPTION 'Advisor has linked history' USING ERRCODE='NX409'; END IF;
    IF prop.body || changes IS DISTINCT FROM prop.body THEN
        stamp := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
        PERFORM set_config('nexo.user_id',actor.user_id,true);
        UPDATE nexo.records r SET body=r.body || changes || jsonb_build_object('updatedAt',stamp),
            updated=stamp,revision=r.revision+1 WHERE r.id=prop.id AND r.workspace_id=actor.workspace_id
            RETURNING r.* INTO prop;
    END IF;
    RETURN QUERY SELECT prop.body || jsonb_build_object('workspaceId',actor.workspace_id),prop.revision;
END;
$$;
REVOKE ALL ON FUNCTION nexo.update_property_relationships(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.update_property_relationships(text,text,bigint,jsonb) TO nexo_client_writer;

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
                 ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
