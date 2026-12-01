-- Laboratory only; apply transactionally after 0004.
GRANT INSERT (id,kind,body,updated,workspace_id,revision) ON nexo.records TO nexo_client_writer;

CREATE POLICY client_insert_scope ON nexo.records FOR INSERT TO nexo_client_writer
WITH CHECK (
    kind = 'clients'
    AND workspace_id = NULLIF(current_setting('nexo.workspace_id',true),'')
    AND NULLIF(current_setting('nexo.user_id',true),'') IS NOT NULL
    AND body->>'createdById' = current_setting('nexo.user_id',true)
    AND body->>'workspaceId' = workspace_id AND body->>'id' = id
    AND revision = 1
    AND jsonb_typeof(body->'name') = 'string'
    AND length(btrim(body->>'name')) BETWEEN 1 AND 120
    AND body->>'role' IN ('Comprador','Propietario','Inquilino','Inversor')
    AND body->>'currency' IN ('USD','BOB')
    AND (
        (current_setting('nexo.user_role',true) = 'advisor'
         AND body->>'advisorId' = current_setting('nexo.user_id',true))
        OR (current_setting('nexo.user_role',true) = 'admin'
            AND body->'advisorId' = 'null'::jsonb)
    )
);

CREATE TABLE nexo.client_creation_requests (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    actor_id text NOT NULL,
    request_key text NOT NULL CHECK (length(request_key) BETWEEN 16 AND 128),
    payload_hash text NOT NULL CHECK (length(payload_hash)=64),
    record_id text NOT NULL,
    PRIMARY KEY (workspace_id,actor_id,request_key),
    UNIQUE (workspace_id,record_id),
    FOREIGN KEY (workspace_id,actor_id) REFERENCES nexo.users(workspace_id,id),
    FOREIGN KEY (workspace_id,record_id) REFERENCES nexo.records(workspace_id,id)
);
ALTER TABLE nexo.client_creation_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexo.client_creation_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY creation_request_scope ON nexo.client_creation_requests
FOR ALL TO nexo_client_writer
USING (
    workspace_id = NULLIF(current_setting('nexo.workspace_id',true),'')
    AND actor_id = NULLIF(current_setting('nexo.user_id',true),'')
)
WITH CHECK (
    workspace_id = NULLIF(current_setting('nexo.workspace_id',true),'')
    AND actor_id = NULLIF(current_setting('nexo.user_id',true),'')
);
GRANT SELECT, INSERT ON nexo.client_creation_requests TO nexo_client_writer;

CREATE FUNCTION nexo.audit_client_create() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES ('create_client_v2',NEW.id,NEW.updated,NEW.workspace_id,
            NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.audit_client_create() FROM PUBLIC;
CREATE TRIGGER audit_client_create AFTER INSERT ON nexo.records
FOR EACH ROW WHEN (NEW.kind = 'clients')
EXECUTE FUNCTION nexo.audit_client_create();
