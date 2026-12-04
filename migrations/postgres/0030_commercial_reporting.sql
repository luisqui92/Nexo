-- Current-state management reports and actionable inbox; no background delivery.
CREATE INDEX core_pending_agenda ON nexo.records(workspace_id,(body->>'date'),id)
 WHERE kind='events' AND body->>'status'='Pendiente';
CREATE INDEX core_new_inquiries ON nexo.inquiries(workspace_id,id)
 WHERE status='Nueva' AND core_request_key IS NOT NULL;

CREATE FUNCTION nexo.commercial_report(p_token text,p_advisor text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; result jsonb; pipeline jsonb; leads jsonb; local_day text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 IF p_advisor IS NOT NULL THEN
   PERFORM 1 FROM nexo.users WHERE id=p_advisor AND workspace_id=a.workspace_id AND role='advisor';
   IF NOT FOUND THEN RAISE EXCEPTION 'Not found' USING ERRCODE='NX404'; END IF;
 END IF;
 local_day:=to_char(statement_timestamp() AT TIME ZONE 'America/La_Paz','YYYY-MM-DD');
 WITH scoped AS (
  SELECT kind,body FROM nexo.records r WHERE r.workspace_id=a.workspace_id
   AND (p_advisor IS NULL OR CASE WHEN kind='properties' THEN
     jsonb_typeof(body->'advisorIds')='array' AND body->'advisorIds'?p_advisor ELSE body->>'advisorId'=p_advisor END)
 )
 SELECT jsonb_build_object(
  'clients',count(*) FILTER(WHERE kind='clients'),
  'unassignedClients',count(*) FILTER(WHERE kind='clients' AND NULLIF(body->>'advisorId','') IS NULL),
  'availableProperties',count(*) FILTER(WHERE kind='properties' AND body->>'status'='Disponible'),
  'draftVisits',count(*) FILTER(WHERE kind='visits' AND body->>'status'='Borrador'),
  'confirmedVisits',count(*) FILTER(WHERE kind='visits' AND body->>'status'='Confirmada'),
  'pendingEvents',count(*) FILTER(WHERE kind='events' AND body->>'status'='Pendiente'),
  'overdueEvents',count(*) FILTER(WHERE kind='events' AND body->>'status'='Pendiente'
    AND left(body->>'date',10)<local_day AND pg_input_is_valid(body->>'date','timestamp without time zone')))
 INTO result FROM scoped;
 SELECT COALESCE(jsonb_agg(to_jsonb(q) ORDER BY q.stage,q.currency),'[]'::jsonb) INTO pipeline FROM (
 SELECT CASE WHEN body->>'stage' IN ('Contacto','Visita','Oferta','Negociación','Cierre','Descartada') THEN body->>'stage' ELSE 'Sin clasificar' END AS stage,
 CASE WHEN body->>'currency' IN ('USD','BOB') THEN body->>'currency' ELSE 'Sin clasificar' END AS currency,
 count(*) AS count,
 COALESCE(sum(CASE WHEN jsonb_typeof(body->'value')='number' THEN
  CASE WHEN (body->>'value')::numeric BETWEEN 0 AND 1000000000000 AND body->>'currency' IN ('USD','BOB')
   THEN (body->>'value')::numeric END END),0) AS "declaredValue",
 count(*) FILTER(WHERE CASE WHEN jsonb_typeof(body->'value')='number' THEN
  (body->>'value')::numeric NOT BETWEEN 0 AND 1000000000000 OR COALESCE(body->>'currency','') NOT IN ('USD','BOB') ELSE true END) AS "unknownValue"
 FROM nexo.records WHERE workspace_id=a.workspace_id AND kind='operations'
 AND (p_advisor IS NULL OR body->>'advisorId'=p_advisor) GROUP BY 1,2
 ) q;
 IF p_advisor IS NULL THEN
  SELECT jsonb_build_object('new',count(*) FILTER(WHERE status='Nueva'),'converted',count(*) FILTER(WHERE status='Convertida'),
   'discarded',count(*) FILTER(WHERE status='Descartada')) INTO leads
  FROM nexo.inquiries WHERE workspace_id=a.workspace_id AND core_request_key IS NOT NULL;
 END IF;
 RETURN jsonb_build_object('asOf',statement_timestamp(),'localDate',local_day,'timezone','America/La_Paz',
  'advisorId',p_advisor,'counts',result,'pipeline',pipeline,'inquiries',leads,'basis','current_state_not_revenue');
END;
$$;

CREATE FUNCTION nexo.actionable_inbox(p_token text,p_after text,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; items jsonb; next_id text; local_day text; next_week text;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 OR p_after IS NULL
   OR (p_after<>'' AND p_after !~ '^[012]-[A-Za-z0-9_-]{1,128}$')
 THEN RAISE EXCEPTION 'Invalid page' USING ERRCODE='NX400'; END IF;
 local_day:=to_char(statement_timestamp() AT TIME ZONE 'America/La_Paz','YYYY-MM-DD');
 next_week:=to_char((statement_timestamp() AT TIME ZONE 'America/La_Paz')::date+7,'YYYY-MM-DD');
 WITH alerts AS (
  SELECT '0-'||r.id AS cursor,r.id,'agenda' AS kind,
    CASE WHEN left(r.body->>'date',10)<local_day THEN 'overdue'
         WHEN left(r.body->>'date',10)=local_day THEN 'today' ELSE 'upcoming' END AS category,
    r.body->>'date' AS due,r.body->>'advisorId' AS adviser,r.revision,
    left(COALESCE(r.body->>'title','Actividad'),200) AS title
  FROM nexo.records r WHERE r.workspace_id=a.workspace_id AND r.kind='events' AND r.body->>'status'='Pendiente'
   AND (a.user_role='admin' OR r.body->>'advisorId'=a.user_id)
   AND r.body->>'date' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?$'
   AND pg_input_is_valid(r.body->>'date','timestamp without time zone')
   AND left(r.body->>'date',10)<=next_week
  UNION ALL
  SELECT '1-'||i.id,i.id,'inquiry','new',NULL,NULL,i.revision,'Nuevo interesado'
  FROM nexo.inquiries i WHERE a.user_role='admin' AND i.workspace_id=a.workspace_id AND i.status='Nueva' AND i.core_request_key IS NOT NULL
  UNION ALL
  SELECT '2-'||r.id,r.id,'client','unassigned',NULL,NULL,r.revision,'Cliente sin asignar'
  FROM nexo.records r WHERE a.user_role='admin' AND r.workspace_id=a.workspace_id AND r.kind='clients'
   AND NULLIF(r.body->>'advisorId','') IS NULL
 )
 SELECT COALESCE(jsonb_agg(jsonb_build_object('id',q.id,'kind',q.kind,'category',q.category,'due',q.due,
   'advisorId',q.adviser,'revision',q.revision,'title',q.title,'cursor',q.cursor) ORDER BY q.cursor COLLATE "C"),'[]'::jsonb)
 INTO items FROM (SELECT * FROM alerts WHERE cursor COLLATE "C">p_after COLLATE "C"
  ORDER BY cursor COLLATE "C" LIMIT p_limit+1) q;
 IF jsonb_array_length(items)>p_limit THEN next_id:=items->(p_limit-1)->>'cursor'; items:=items-p_limit; END IF;
 RETURN jsonb_build_object('items',items,'limit',p_limit,'nextCursor',next_id,'localDate',local_day,'timezone','America/La_Paz');
END;
$$;
REVOKE ALL ON FUNCTION nexo.commercial_report(text,text),nexo.actionable_inbox(text,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.commercial_report(text,text),nexo.actionable_inbox(text,text,integer) TO nexo_crm_reader;
