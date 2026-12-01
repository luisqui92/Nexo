-- Laboratory only. Apply as the trusted table owner with BYPASSRLS.
-- No general UPDATE grant for properties.
CREATE FUNCTION nexo.edit_property(p_token_hash text,p_id text,p_revision bigint,p_patch jsonb)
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
        IF EXISTS (SELECT 1 FROM nexo.publications p WHERE p.property_id=prop.id AND p.workspace_id=actor.workspace_id)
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
REVOKE ALL ON FUNCTION nexo.edit_property(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.edit_property(text,text,bigint,jsonb) TO nexo_client_writer;

-- Distinguish property edits from client edits in the existing audit trigger.
CREATE OR REPLACE FUNCTION nexo.audit_client_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES (CASE WHEN OLD.body->'advisorId' IS DISTINCT FROM NEW.body->'advisorId'
                   OR OLD.body->'advisorIds' IS DISTINCT FROM NEW.body->'advisorIds'
                 THEN 'assign_' || NEW.kind || '_v2'
                 WHEN NEW.kind='properties' THEN 'update_property_v2'
                 ELSE 'update_client_v2' END,
            NEW.id,NEW.updated,NEW.workspace_id,NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
