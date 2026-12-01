-- Apply once, transactionally, after the baseline import in a private database.
-- The trusted backend must derive all context from a verified session.
-- Do not give this role or its login credentials to end users.
CREATE ROLE nexo_crm_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
REVOKE ALL ON SCHEMA nexo FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA nexo FROM PUBLIC;
GRANT USAGE ON SCHEMA nexo TO nexo_crm_reader;
GRANT SELECT ON nexo.records TO nexo_crm_reader;

ALTER TABLE nexo.records ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexo.records FORCE ROW LEVEL SECURITY;

CREATE POLICY crm_read_scope ON nexo.records
    FOR SELECT TO nexo_crm_reader
    USING (
        workspace_id = NULLIF(current_setting('nexo.workspace_id', true), '')
        AND NULLIF(current_setting('nexo.user_id', true), '') IS NOT NULL
        AND kind IN ('clients','properties','visits','operations','events')
        AND (
            current_setting('nexo.user_role', true) = 'admin'
            OR (
                current_setting('nexo.user_role', true) = 'advisor'
                AND CASE WHEN kind = 'properties' THEN
                    jsonb_typeof(body->'advisorIds') = 'array'
                    AND (body->'advisorIds') ? current_setting('nexo.user_id', true)
                ELSE
                    jsonb_typeof(body->'advisorId') = 'string'
                    AND body->>'advisorId' = current_setting('nexo.user_id', true)
                END
            )
        )
    );
-- No write policies, no credentials, no access to sessions or other private tables.
