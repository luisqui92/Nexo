-- Laboratory only. No external provider is enabled by this migration.
-- All money values are simulated integer micro-USD (1 USD = 1,000,000).
-- Missing configuration means zero permitted provider reservations.
CREATE TABLE nexo.ai_simulated_plans (
    workspace_id text PRIMARY KEY REFERENCES nexo.workspaces(id),
    monthly_budget bigint NOT NULL CHECK(monthly_budget BETWEEN 0 AND 1000000000000),
    input_limit integer NOT NULL CHECK(input_limit BETWEEN 1 AND 100000),
    output_limit integer NOT NULL CHECK(output_limit BETWEEN 1 AND 100000),
    input_rate bigint NOT NULL CHECK(input_rate BETWEEN 0 AND 1000000000),
    output_rate bigint NOT NULL CHECK(output_rate BETWEEN 0 AND 1000000000),
    CHECK(input_rate+output_rate>0)
);
CREATE TABLE nexo.ai_simulated_monthly (
    workspace_id text NOT NULL REFERENCES nexo.workspaces(id),
    period date NOT NULL CHECK(EXTRACT(DAY FROM period)=1),
    reserved bigint NOT NULL DEFAULT 0 CHECK(reserved>=0),
    measured bigint NOT NULL DEFAULT 0 CHECK(measured>=0 AND measured<=reserved),
    PRIMARY KEY(workspace_id,period)
);
CREATE TABLE nexo.ai_simulated_calls (
    job_id text NOT NULL,
    attempt integer NOT NULL,
    workspace_id text NOT NULL,
    period date NOT NULL,
    reserved bigint NOT NULL CHECK(reserved>0),
    input_limit integer NOT NULL,
    output_limit integer NOT NULL,
    input_rate bigint NOT NULL,
    output_rate bigint NOT NULL,
    input_tokens integer,
    output_tokens integer,
    measured bigint CHECK(measured BETWEEN 0 AND reserved),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    settled_at timestamptz,
    PRIMARY KEY(job_id,attempt),
    FOREIGN KEY(job_id,attempt) REFERENCES nexo.ai_attempts(job_id,attempt),
    FOREIGN KEY(workspace_id,job_id) REFERENCES nexo.ai_jobs(workspace_id,id),
    FOREIGN KEY(workspace_id,period) REFERENCES nexo.ai_simulated_monthly(workspace_id,period),
    CHECK ((settled_at IS NULL AND measured IS NULL AND input_tokens IS NULL AND output_tokens IS NULL)
        OR (settled_at IS NOT NULL AND measured IS NOT NULL
            AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
            AND input_tokens BETWEEN 0 AND input_limit AND output_tokens BETWEEN 0 AND output_limit))
);
REVOKE ALL ON nexo.ai_simulated_plans,nexo.ai_simulated_monthly,nexo.ai_simulated_calls FROM PUBLIC;

CREATE FUNCTION nexo.simulated_cost(p_input integer,p_output integer,p_input_rate bigint,p_output_rate bigint)
RETURNS bigint LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
    SELECT ceil((p_input::numeric*p_input_rate+p_output::numeric*p_output_rate)/1000000)::bigint
$$;
REVOKE ALL ON FUNCTION nexo.simulated_cost(integer,integer,bigint,bigint) FROM PUBLIC;

-- A reservation can be issued once per attempt. On uncertain outcomes it
-- remains charged against the ceiling; there is deliberately no refund.
CREATE FUNCTION nexo.reserve_simulated_call(p_job text,p_lease text)
RETURNS TABLE(input_limit integer,output_limit integer,reserved bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; plan nexo.ai_simulated_plans%ROWTYPE; bucket date; amount bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() OR NOT nexo.ai_job_valid(job) THEN RETURN; END IF;
    IF EXISTS(SELECT 1 FROM nexo.ai_simulated_calls c WHERE c.job_id=job.id AND c.attempt=job.attempts)
    THEN RETURN; END IF;
    IF NOT EXISTS(SELECT 1 FROM nexo.ai_attempts a WHERE a.job_id=job.id AND a.attempt=job.attempts AND a.outcome='claimed')
    THEN RETURN; END IF;
    SELECT l.* INTO plan FROM nexo.ai_simulated_plans l WHERE l.workspace_id=job.workspace_id FOR SHARE;
    IF NOT FOUND THEN RETURN; END IF;
    amount:=nexo.simulated_cost(plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    IF amount<=0 OR amount>plan.monthly_budget THEN RETURN; END IF;
    bucket:=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC'))::date;
    INSERT INTO nexo.ai_simulated_monthly(workspace_id,period) VALUES(job.workspace_id,bucket)
        ON CONFLICT(workspace_id,period) DO NOTHING;
    UPDATE nexo.ai_simulated_monthly m SET reserved=m.reserved+amount
        WHERE m.workspace_id=job.workspace_id AND m.period=bucket
          AND m.reserved+amount<=plan.monthly_budget;
    IF NOT FOUND THEN RETURN; END IF;
    INSERT INTO nexo.ai_simulated_calls(job_id,attempt,workspace_id,period,reserved,input_limit,output_limit,input_rate,output_rate)
        VALUES(job.id,job.attempts,job.workspace_id,bucket,amount,plan.input_limit,plan.output_limit,plan.input_rate,plan.output_rate);
    RETURN QUERY SELECT plan.input_limit,plan.output_limit,amount;
END;
$$;
REVOKE ALL ON FUNCTION nexo.reserve_simulated_call(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.reserve_simulated_call(text,text) TO nexo_ai_worker;

-- Settle while the same lease is valid. Actual simulated measurement never
-- increases or releases the reserved monthly amount.
CREATE FUNCTION nexo.settle_simulated_call(p_job text,p_lease text,p_input integer,p_output integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE job nexo.ai_jobs%ROWTYPE; call_row nexo.ai_simulated_calls%ROWTYPE; amount bigint;
BEGIN
    SELECT j.* INTO job FROM nexo.ai_jobs j WHERE j.id=p_job AND j.status='running'
        AND j.lease_token=p_lease AND j.lease_until>clock_timestamp() FOR UPDATE;
    IF NOT FOUND OR job.lease_until<=clock_timestamp() THEN RETURN false; END IF;
    SELECT c.* INTO call_row FROM nexo.ai_simulated_calls c WHERE c.job_id=job.id AND c.attempt=job.attempts FOR UPDATE;
    IF NOT FOUND OR call_row.settled_at IS NOT NULL THEN RETURN false; END IF;
    IF p_input IS NULL OR p_output IS NULL OR p_input<0 OR p_output<0
        OR p_input>call_row.input_limit OR p_output>call_row.output_limit
    THEN RAISE EXCEPTION 'Invalid simulated usage' USING ERRCODE='NX400'; END IF;
    amount:=nexo.simulated_cost(p_input,p_output,call_row.input_rate,call_row.output_rate);
    UPDATE nexo.ai_simulated_calls c SET input_tokens=p_input,output_tokens=p_output,
        measured=amount,settled_at=clock_timestamp() WHERE c.job_id=job.id AND c.attempt=job.attempts;
    UPDATE nexo.ai_simulated_monthly m SET measured=m.measured+amount
        WHERE m.workspace_id=job.workspace_id AND m.period=call_row.period;
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION nexo.settle_simulated_call(text,text,integer,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.settle_simulated_call(text,text,integer,integer) TO nexo_ai_worker;
