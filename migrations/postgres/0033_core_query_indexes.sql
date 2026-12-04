-- Keyset order must match the C collation used in API queries.
CREATE INDEX records_core_page ON nexo.records(workspace_id,kind,id COLLATE "C");
CREATE INDEX records_core_advisor_page ON nexo.records(workspace_id,kind,(body->>'advisorId'),id COLLATE "C")
 WHERE jsonb_typeof(body->'advisorId')='string';
CREATE INDEX records_core_property_advisors ON nexo.records USING gin ((body->'advisorIds'))
 WHERE kind='properties' AND jsonb_typeof(body->'advisorIds')='array';
