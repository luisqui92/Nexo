-- Nexo Social: operator-assisted inbound capture, no external transport.
CREATE TABLE nexo.social_inbox (
 id text PRIMARY KEY DEFAULT gen_random_uuid()::text,
 workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
 channel text NOT NULL CHECK(channel IN ('facebook','instagram','tiktok','whatsapp')),
 external_key text NOT NULL CHECK(length(external_key) BETWEEN 1 AND 180),
 kind text NOT NULL CHECK(kind IN ('comment','message')),
 message text NOT NULL CHECK(length(message) BETWEEN 1 AND 4000),
 property_id text,
 captured_by text NOT NULL,
 captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','handled')),
 handled_by text,
 handled_at timestamptz,
 UNIQUE(workspace_id,channel,external_key),
 FOREIGN KEY(workspace_id,property_id) REFERENCES nexo.records(workspace_id,id),
 FOREIGN KEY(workspace_id,captured_by) REFERENCES nexo.users(workspace_id,id),
 FOREIGN KEY(workspace_id,handled_by) REFERENCES nexo.users(workspace_id,id)
);
CREATE INDEX social_pending_page ON nexo.social_inbox(workspace_id,status,id COLLATE "C");
REVOKE ALL ON nexo.social_inbox FROM PUBLIC;
ALTER TABLE nexo.social_inbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexo.social_inbox FORCE ROW LEVEL SECURITY;

-- Only explicitly linked properties. Return minimum commercial facts,
-- no owner/address/phone/internal notes, no invented price or availability.
CREATE FUNCTION nexo.social_item(i nexo.social_inbox)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE b jsonb; facts jsonb; draft text; price numeric; available boolean:=false;
BEGIN
 IF i.property_id IS NOT NULL THEN
   SELECT body INTO b FROM nexo.records WHERE id=i.property_id AND workspace_id=i.workspace_id AND kind='properties';
 END IF;
 IF b IS NULL THEN
   draft:='¡Hola! Gracias por tu interés. ¿Nos confirmas cuál es el inmueble que te interesa? Un asesor podrá ayudarte.';
 ELSE
   available:=COALESCE(b->>'status'='Disponible',false);
   IF jsonb_typeof(b->'price')='number' AND b->>'currency' IN ('BOB','USD') THEN
     price:=(b->>'price')::numeric;
     IF price<=0 OR price>1000000000000 THEN price:=NULL; END IF;
   END IF;
   facts:=jsonb_build_object('id',i.property_id,'title',left(b->>'title',180),'zone',left(b->>'zone',180),
     'operation',b->>'operation','available',available,'price',price,'currency',CASE WHEN price IS NOT NULL THEN b->>'currency' END);
   IF available THEN
     draft:='¡Hola! Gracias por tu interés. Según nuestro registro, el inmueble está disponible.';
     IF price IS NOT NULL THEN draft:=draft||' El precio registrado es '||price::text||' '||(b->>'currency')||'.'; END IF;
     draft:=draft||' ¿Te gustaría que un asesor te ayude a coordinar una visita?';
   ELSE
     draft:='¡Hola! Gracias por tu interés. Por el momento debemos confirmar la disponibilidad de ese inmueble. Un asesor puede ayudarte a revisar las opciones.';
   END IF;
 END IF;
 RETURN jsonb_build_object('id',i.id,'channel',i.channel,'externalKey',i.external_key,'kind',i.kind,
    'message',i.message,'propertyId',i.property_id,'facts',facts,'draft',draft,
    'draftSource','verified_template_not_ai','status',i.status,'capturedAt',i.captured_at,'handledAt',i.handled_at);
END;
$$;
REVOKE ALL ON FUNCTION nexo.social_item(nexo.social_inbox) FROM PUBLIC;

CREATE FUNCTION nexo.social_capture(p_token text,p_data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; i nexo.social_inbox%ROWTYPE; prop text;
BEGIN
 SELECT * INTO a FROM nexo.manager_scope(p_token);
 IF p_data IS NULL OR jsonb_typeof(p_data)<>'object' OR p_data-ARRAY['channel','externalKey','kind','message','propertyId']<>'{}'::jsonb
    OR COALESCE(p_data->>'channel','') NOT IN ('facebook','instagram','tiktok','whatsapp')
    OR COALESCE(p_data->>'kind','') NOT IN ('comment','message')
    OR jsonb_typeof(p_data->'externalKey') IS DISTINCT FROM 'string'
    OR length(btrim(p_data->>'externalKey')) NOT BETWEEN 1 AND 180
    OR jsonb_typeof(p_data->'message') IS DISTINCT FROM 'string'
    OR length(btrim(p_data->>'message')) NOT BETWEEN 1 AND 4000
    OR (p_data ? 'propertyId' AND jsonb_typeof(p_data->'propertyId') NOT IN ('null','string'))
 THEN RAISE EXCEPTION 'Invalid capture' USING ERRCODE='NX400'; END IF;
 prop:=p_data->>'propertyId';
 IF prop IS NOT NULL THEN
   PERFORM 1 FROM nexo.records WHERE id=prop AND workspace_id=a.wid AND kind='properties' FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 END IF;
 INSERT INTO nexo.social_inbox(workspace_id,channel,external_key,kind,message,property_id,captured_by)
 VALUES(a.wid,p_data->>'channel',btrim(p_data->>'externalKey'),p_data->>'kind',btrim(p_data->>'message'),prop,a.uid)
 ON CONFLICT(workspace_id,channel,external_key) DO NOTHING RETURNING * INTO i;
 IF NOT FOUND THEN
   SELECT * INTO i FROM nexo.social_inbox WHERE workspace_id=a.wid AND channel=p_data->>'channel' AND external_key=btrim(p_data->>'externalKey');
   IF i.kind IS DISTINCT FROM p_data->>'kind' OR i.message IS DISTINCT FROM btrim(p_data->>'message') OR i.property_id IS DISTINCT FROM prop
   THEN RAISE EXCEPTION 'Capture conflict' USING ERRCODE='NX409'; END IF;
 ELSE
   INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
   VALUES('social_capture_v2',i.id,to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),a.wid,a.uid);
 END IF;
 RETURN nexo.social_item(i);
END;
$$;

CREATE FUNCTION nexo.social_page(p_token text,p_after text,p_limit integer,p_status text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; items jsonb; cursor_id text;
BEGIN
 SELECT * INTO a FROM nexo.manager_scope(p_token);
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL OR length(p_after)>128
 OR p_status IS NULL OR p_status NOT IN ('pending','handled') THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
 SELECT COALESCE(jsonb_agg(nexo.social_item(q.i) ORDER BY q.id COLLATE "C"),'[]'::jsonb)
 INTO items FROM (SELECT i,i.id FROM nexo.social_inbox i WHERE i.workspace_id=a.wid AND i.status=p_status
 AND i.id COLLATE "C">p_after COLLATE "C" ORDER BY i.id COLLATE "C" LIMIT p_limit+1) q;
 IF jsonb_array_length(items)>p_limit THEN cursor_id:=items->(p_limit-1)->>'id'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',cursor_id);
END;
$$;

CREATE FUNCTION nexo.social_handle(p_token text,p_id text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; i nexo.social_inbox%ROWTYPE;
BEGIN
 SELECT * INTO a FROM nexo.manager_scope(p_token);
 SELECT * INTO i FROM nexo.social_inbox WHERE id=p_id AND workspace_id=a.wid FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 IF i.status='pending' THEN
   UPDATE nexo.social_inbox SET status='handled',handled_by=a.uid,handled_at=clock_timestamp() WHERE id=i.id RETURNING * INTO i;
   INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
   VALUES('social_handled_manually_v2',i.id,to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),a.wid,a.uid);
 END IF;
 RETURN nexo.social_item(i);
END;
$$;
REVOKE ALL ON FUNCTION nexo.social_capture(text,jsonb),nexo.social_page(text,text,integer,text),nexo.social_handle(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.social_capture(text,jsonb),nexo.social_page(text,text,integer,text),nexo.social_handle(text,text) TO nexo_authenticator;
