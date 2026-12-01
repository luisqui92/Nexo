-- Laboratory only; apply after 0003 in a transaction.
CREATE ROLE nexo_client_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT nexo_crm_reader TO nexo_client_writer;
ALTER TABLE nexo.records ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0);
ALTER TABLE nexo.audit ADD COLUMN workspace_id text;
ALTER TABLE nexo.audit ADD COLUMN actor_id text;
GRANT UPDATE (body, updated, revision) ON nexo.records TO nexo_client_writer;

CREATE POLICY client_update_scope ON nexo.records FOR UPDATE TO nexo_client_writer
USING (
    kind = 'clients'
    AND workspace_id = NULLIF(current_setting('nexo.workspace_id', true), '')
    AND NULLIF(current_setting('nexo.user_id', true), '') IS NOT NULL
    AND (current_setting('nexo.user_role', true) = 'admin'
        OR (current_setting('nexo.user_role', true) = 'advisor'
            AND body->>'advisorId' = current_setting('nexo.user_id', true)))
)
WITH CHECK (
    kind = 'clients'
    AND workspace_id = NULLIF(current_setting('nexo.workspace_id', true), '')
    AND NULLIF(current_setting('nexo.user_id', true), '') IS NOT NULL
    AND (current_setting('nexo.user_role', true) = 'admin'
        OR (current_setting('nexo.user_role', true) = 'advisor'
            AND body->>'advisorId' = current_setting('nexo.user_id', true)))
);

CREATE FUNCTION nexo.guard_client_update() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF current_user = 'nexo_client_writer' THEN
        IF NEW.kind <> 'clients' OR NEW.revision <> OLD.revision + 1
           OR (NEW.body - ARRAY['name','phone','email','notes','updatedAt'])
              IS DISTINCT FROM (OLD.body - ARRAY['name','phone','email','notes','updatedAt'])
        THEN RAISE EXCEPTION 'Invalid client update' USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_client_update BEFORE UPDATE ON nexo.records
FOR EACH ROW EXECUTE FUNCTION nexo.guard_client_update();

CREATE FUNCTION nexo.audit_client_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
    VALUES ('update_client_v2',NEW.id,NEW.updated,NEW.workspace_id,
            NULLIF(current_setting('nexo.user_id',true),''));
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.audit_client_update() FROM PUBLIC;
CREATE TRIGGER audit_client_update AFTER UPDATE ON nexo.records
FOR EACH ROW WHEN (OLD.revision IS DISTINCT FROM NEW.revision)
EXECUTE FUNCTION nexo.audit_client_update();
