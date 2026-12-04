-- Narrow preference mutation; the existing direct-write guard stays intact.
CREATE INDEX records_available_match ON nexo.records(workspace_id,id COLLATE "C")
 WHERE kind='properties' AND body->>'status'='Disponible';

CREATE FUNCTION nexo.edit_client_preferences(p_token text,p_id text,p_revision bigint,p_patch jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; c nexo.records%ROWTYPE; merged jsonb; k text; v jsonb; stamp text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF p_revision IS NULL OR p_revision<1 OR p_patch IS NULL OR jsonb_typeof(p_patch)<>'object'
    OR p_patch='{}'::jsonb OR p_patch-ARRAY['intent','propertyType','budget','currency','bedrooms','zones','needs']<>'{}'::jsonb
 THEN RAISE EXCEPTION 'Invalid preferences' USING ERRCODE='NX400'; END IF;
 FOR k,v IN SELECT key,value FROM jsonb_each(p_patch) LOOP
    IF k IN ('zones','needs') THEN
       IF jsonb_typeof(v)<>'array' THEN RAISE EXCEPTION 'Invalid list' USING ERRCODE='NX400'; END IF;
       IF jsonb_array_length(v)>30 OR EXISTS(SELECT 1 FROM jsonb_array_elements(v) e
          WHERE jsonb_typeof(e)<>'string' OR length(btrim(e#>>'{}')) NOT BETWEEN 1 AND
             (CASE WHEN k='zones' THEN 180 ELSE 300 END))
       THEN RAISE EXCEPTION 'Invalid list' USING ERRCODE='NX400'; END IF;
    ELSIF k='currency' THEN
       IF jsonb_typeof(v)<>'string' OR (v#>>'{}') NOT IN ('USD','BOB')
       THEN RAISE EXCEPTION 'Invalid currency' USING ERRCODE='NX400'; END IF;
    ELSIF v='null'::jsonb THEN CONTINUE;
    ELSIF k='intent' THEN
       IF jsonb_typeof(v)<>'string' OR (v#>>'{}') NOT IN ('Venta','Alquiler')
       THEN RAISE EXCEPTION 'Invalid operation' USING ERRCODE='NX400'; END IF;
    ELSIF k='propertyType' THEN
       IF jsonb_typeof(v)<>'string' OR (v#>>'{}') NOT IN ('Departamento','Casa','Terreno','Oficina','Local comercial')
       THEN RAISE EXCEPTION 'Invalid property type' USING ERRCODE='NX400'; END IF;
    ELSE
       IF jsonb_typeof(v)<>'number' THEN RAISE EXCEPTION 'Invalid number' USING ERRCODE='NX400'; END IF;
       IF k='budget' AND (v#>>'{}')::numeric NOT BETWEEN 0.01 AND 1000000000000
          OR k='bedrooms' AND ((v#>>'{}')::numeric NOT BETWEEN 0 AND 30 OR trunc((v#>>'{}')::numeric)<>(v#>>'{}')::numeric)
       THEN RAISE EXCEPTION 'Invalid number' USING ERRCODE='NX400'; END IF;
    END IF;
 END LOOP;
 SELECT * INTO c FROM nexo.records r WHERE r.id=p_id AND r.workspace_id=a.workspace_id AND r.kind='clients' FOR UPDATE;
 IF NOT FOUND OR (a.user_role<>'admin' AND c.body->>'advisorId' IS DISTINCT FROM a.user_id)
 THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 IF c.revision<>p_revision THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='NX409'; END IF;
 merged:=c.body||p_patch;
 IF (p_patch?'budget' OR p_patch?'currency') AND merged->>'budget' IS NOT NULL
    AND (COALESCE(merged->>'currency','') NOT IN ('USD','BOB')
     OR (p_patch?'currency' AND NOT p_patch?'budget' AND c.body->>'currency' IS DISTINCT FROM merged->>'currency'))
 THEN RAISE EXCEPTION 'Budget currency must be confirmed' USING ERRCODE='NX400'; END IF;
 IF merged=c.body THEN RETURN jsonb_build_object('item',c.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',c.revision); END IF;
 stamp:=to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
 PERFORM set_config('nexo.user_id',a.user_id,true);
 UPDATE nexo.records r SET body=merged||jsonb_build_object('updatedAt',stamp),updated=stamp,revision=r.revision+1
  WHERE r.id=c.id AND r.workspace_id=a.workspace_id RETURNING * INTO c;
 RETURN jsonb_build_object('item',c.body||jsonb_build_object('workspaceId',a.workspace_id),'revision',c.revision);
END;
$$;
REVOKE ALL ON FUNCTION nexo.edit_client_preferences(text,text,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.edit_client_preferences(text,text,bigint,jsonb) TO nexo_client_writer;
