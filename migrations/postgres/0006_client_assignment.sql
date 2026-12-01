-- Laboratory only. Apply as the trusted schema owner with BYPASSRLS.
-- The API role receives only EXECUTE on the narrow transfer function.
CREATE INDEX records_client_link ON nexo.records(workspace_id,kind,(body->>'clientId'),id);

-- Inherited login roles must not bypass the protected-field guard by omitting SET ROLE.
CREATE OR REPLACE FUNCTION nexo.guard_client_update() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF current_user <> (SELECT pg_get_userbyid(relowner) FROM pg_class
                        WHERE oid = 'nexo.records'::regclass) THEN
        IF NEW.kind <> 'clients' OR NEW.revision <> OLD.revision + 1
           OR (NEW.body - ARRAY['name','phone','email','notes','updatedAt'])
              IS DISTINCT FROM (OLD.body - ARRAY['name','phone','email','notes','updatedAt'])
        THEN RAISE EXCEPTION 'Invalid client update' USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION nexo.audit_client_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES (CASE WHEN OLD.body->'advisorId' IS DISTINCT FROM NEW.body->'advisorId'
                   OR OLD.body->'advisorIds' IS DISTINCT FROM NEW.body->'advisorIds'
                 THEN 'assign_' || NEW.kind || '_v2' ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,
            NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;

CREATE FUNCTION nexo.transfer_client(p_token_hash text, p_id text, p_revision bigint, p_advisor text)
RETURNS TABLE (item jsonb, revision bigint, transferred bigint, properties_granted bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    actor record;
    client nexo.records%ROWTYPE;
    link nexo.records%ROWTYPE;
    property nexo.records%ROWTYPE;
    property_ids text[] := ARRAY[]::text[];
    pid text;
    stamp text := to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
    moved bigint := 0;
    granted bigint := 0;
BEGIN
    SELECT * INTO actor FROM nexo.resolve_crm_session(p_token_hash);
    IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
    IF actor.user_role <> 'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
    IF p_revision IS NULL OR p_revision < 1 THEN
        RAISE EXCEPTION 'Invalid revision' USING ERRCODE='NX400';
    END IF;
    IF p_advisor IS NOT NULL THEN
        PERFORM 1 FROM nexo.users u WHERE u.id=p_advisor AND u.workspace_id=actor.workspace_id
            AND u.role='advisor' AND u.active=1 FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid advisor' USING ERRCODE='NX400'; END IF;
    END IF;

    SELECT r.* INTO client FROM nexo.records r
    WHERE r.id=p_id AND r.kind='clients' AND r.workspace_id=actor.workspace_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
    IF client.revision <> p_revision THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='NX409'; END IF;

    PERFORM set_config('nexo.user_id',actor.user_id,true);
    -- Lock history in deterministic order, preserving authorship and all other fields.
    FOR link IN SELECT r.* FROM nexo.records r
        WHERE r.workspace_id=actor.workspace_id AND r.kind IN ('visits','operations','events')
          AND r.body->>'clientId'=p_id ORDER BY r.id FOR UPDATE
    LOOP
        pid := NULLIF(link.body->>'propertyId','');
        IF pid IS NOT NULL AND NOT pid=ANY(property_ids) THEN
            property_ids := array_append(property_ids,pid);
        END IF;
        IF (link.body->>'advisorId') IS DISTINCT FROM p_advisor THEN
            UPDATE nexo.records r SET body=r.body || jsonb_build_object('advisorId',p_advisor,'updatedAt',stamp),
                updated=stamp, revision=r.revision+1 WHERE r.id=link.id AND r.workspace_id=actor.workspace_id;
            moved := moved + 1;
        END IF;
    END LOOP;

    -- Reject inconsistent/cross-tenant references; the whole transaction rolls back.
    FOR pid IN SELECT unnest(property_ids) ORDER BY 1 LOOP
        SELECT r.* INTO property FROM nexo.records r
        WHERE r.id=pid AND r.kind='properties' AND r.workspace_id=actor.workspace_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Invalid linked property' USING ERRCODE='NX409'; END IF;
        IF p_advisor IS NOT NULL THEN
            IF property.body ? 'advisorIds' AND jsonb_typeof(property.body->'advisorIds') <> 'array' THEN
                RAISE EXCEPTION 'Invalid property assignments' USING ERRCODE='NX409';
            END IF;
            IF NOT (COALESCE(property.body->'advisorIds','[]'::jsonb) ? p_advisor) THEN
                UPDATE nexo.records r SET
                    body=r.body || jsonb_build_object('advisorIds',COALESCE(r.body->'advisorIds','[]'::jsonb) || to_jsonb(p_advisor),'updatedAt',stamp),
                    updated=stamp, revision=r.revision+1 WHERE r.id=pid AND r.workspace_id=actor.workspace_id;
                granted := granted + 1;
            END IF;
        END IF;
    END LOOP;
    IF (client.body->>'advisorId') IS DISTINCT FROM p_advisor THEN
        UPDATE nexo.records r SET body=r.body || jsonb_build_object('advisorId',p_advisor,'updatedAt',stamp),
            updated=stamp, revision=r.revision+1 WHERE r.id=p_id AND r.workspace_id=actor.workspace_id
            RETURNING r.* INTO client;
    END IF;
    RETURN QUERY SELECT client.body || jsonb_build_object('workspaceId',actor.workspace_id),
                        client.revision,moved,granted;
END;
$$;
REVOKE ALL ON FUNCTION nexo.transfer_client(text,text,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.transfer_client(text,text,bigint,text) TO nexo_client_writer;
