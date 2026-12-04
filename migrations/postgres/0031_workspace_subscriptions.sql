-- Explicit tenant entitlements, not payment processing. Existing tenants remain unmanaged until enrolled.
CREATE TABLE nexo.workspace_subscriptions (
 workspace_id text PRIMARY KEY REFERENCES nexo.workspaces(id),
 plan_code text NOT NULL CHECK(plan_code ~ '^[a-z0-9_-]{1,60}$'),
 status text NOT NULL CHECK(status IN ('active','restricted')),
 advisor_limit integer NOT NULL CHECK(advisor_limit BETWEEN 0 AND 10000),
 client_limit integer NOT NULL CHECK(client_limit BETWEEN 0 AND 10000000),
 property_limit integer NOT NULL CHECK(property_limit BETWEEN 0 AND 10000000),
 analysis_attempts bigint NOT NULL CHECK(analysis_attempts BETWEEN 0 AND 1000000),
 analysis_characters bigint NOT NULL CHECK(analysis_characters BETWEEN 0 AND 10000000000),
 provider_budget bigint NOT NULL CHECK(provider_budget BETWEEN 0 AND 1000000000000),
 transcription_calls integer NOT NULL CHECK(transcription_calls BETWEEN 0 AND 100000),
 transcription_bytes bigint NOT NULL CHECK(transcription_bytes BETWEEN 0 AND 1099511627776),
 admission_seq bigint NOT NULL DEFAULT 0 CHECK(admission_seq>=0),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON nexo.workspace_subscriptions FROM PUBLIC;

-- Only trusted provisioning can change entitlements. Updating limits never enables a provider.
-- The existing usage ledgers and reservations are intentionally preserved.
CREATE FUNCTION nexo.sync_subscription_limits() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 INSERT INTO nexo.ai_usage_limits(workspace_id,monthly_attempts,monthly_characters)
 VALUES(NEW.workspace_id,CASE WHEN NEW.status='active' THEN NEW.analysis_attempts ELSE 0 END,
                         CASE WHEN NEW.status='active' THEN NEW.analysis_characters ELSE 0 END)
 ON CONFLICT(workspace_id) DO UPDATE SET monthly_attempts=excluded.monthly_attempts,monthly_characters=excluded.monthly_characters;
 UPDATE nexo.ai_provider_plans SET monthly_budget=CASE WHEN NEW.status='active' THEN NEW.provider_budget ELSE 0 END
 WHERE workspace_id=NEW.workspace_id;
 INSERT INTO nexo.transcription_plans(workspace_id,enabled,model,monthly_calls,monthly_bytes)
 VALUES(NEW.workspace_id,false,'gpt-4o-mini-transcribe',
   CASE WHEN NEW.status='active' THEN NEW.transcription_calls ELSE 0 END,
   CASE WHEN NEW.status='active' THEN NEW.transcription_bytes ELSE 0 END)
 ON CONFLICT(workspace_id) DO UPDATE SET monthly_calls=excluded.monthly_calls,monthly_bytes=excluded.monthly_bytes;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.sync_subscription_limits() FROM PUBLIC;
CREATE TRIGGER sync_subscription_limits AFTER INSERT OR UPDATE OF status,analysis_attempts,analysis_characters,provider_budget,transcription_calls,transcription_bytes
 ON nexo.workspace_subscriptions FOR EACH ROW EXECUTE FUNCTION nexo.sync_subscription_limits();

-- Protect caps even when the trusted operator later provisions an AI provider.
CREATE FUNCTION nexo.cap_subscription_ai() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE s nexo.workspace_subscriptions%ROWTYPE;
BEGIN
 SELECT * INTO s FROM nexo.workspace_subscriptions WHERE workspace_id=NEW.workspace_id;
 IF NOT FOUND THEN RETURN NEW; END IF;
 IF TG_TABLE_NAME='ai_usage_limits' THEN
   IF NEW.monthly_attempts>(CASE WHEN s.status='active' THEN s.analysis_attempts ELSE 0 END)
      OR NEW.monthly_characters>(CASE WHEN s.status='active' THEN s.analysis_characters ELSE 0 END)
   THEN RAISE EXCEPTION 'Subscription analysis cap' USING ERRCODE='NX402'; END IF;
 ELSIF TG_TABLE_NAME='ai_provider_plans' THEN
   IF NEW.monthly_budget>(CASE WHEN s.status='active' THEN s.provider_budget ELSE 0 END)
   THEN RAISE EXCEPTION 'Subscription provider cap' USING ERRCODE='NX402'; END IF;
 ELSE
   IF NEW.monthly_calls>(CASE WHEN s.status='active' THEN s.transcription_calls ELSE 0 END)
      OR NEW.monthly_bytes>(CASE WHEN s.status='active' THEN s.transcription_bytes ELSE 0 END)
   THEN RAISE EXCEPTION 'Subscription transcription cap' USING ERRCODE='NX402'; END IF;
 END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.cap_subscription_ai() FROM PUBLIC;
CREATE TRIGGER cap_subscription_analysis BEFORE INSERT OR UPDATE ON nexo.ai_usage_limits
 FOR EACH ROW EXECUTE FUNCTION nexo.cap_subscription_ai();
CREATE TRIGGER cap_subscription_provider BEFORE INSERT OR UPDATE ON nexo.ai_provider_plans
 FOR EACH ROW EXECUTE FUNCTION nexo.cap_subscription_ai();
CREATE TRIGGER cap_subscription_transcription BEFORE INSERT OR UPDATE ON nexo.transcription_plans
 FOR EACH ROW EXECUTE FUNCTION nexo.cap_subscription_ai();

-- Row update serializes admissions, including manual CRM creation and inquiry conversion.
-- At stronger isolation levels a conflicting admission must retry, not overbook.
CREATE FUNCTION nexo.check_subscription_growth() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE s nexo.workspace_subscriptions%ROWTYPE; used bigint; cap bigint; resource text;
BEGIN
 IF TG_TABLE_NAME='users' THEN
   IF NEW.role<>'advisor' OR NEW.active<>1 THEN RETURN NEW; END IF;
   IF TG_OP='UPDATE' THEN
     IF OLD.role='advisor' AND OLD.active=1 AND OLD.workspace_id=NEW.workspace_id THEN RETURN NEW; END IF;
   END IF;
   resource:='advisors';
 ELSE
   IF NEW.kind NOT IN ('clients','properties') THEN RETURN NEW; END IF;
   resource:=NEW.kind;
 END IF;
 UPDATE nexo.workspace_subscriptions SET admission_seq=admission_seq+1
 WHERE workspace_id=NEW.workspace_id RETURNING * INTO s;
 IF NOT FOUND THEN RETURN NEW; END IF;
 IF s.status<>'active' THEN RAISE EXCEPTION 'Subscription restricted' USING ERRCODE='NX402'; END IF;
 IF resource='advisors' THEN
   SELECT count(*) INTO used FROM nexo.users WHERE workspace_id=NEW.workspace_id AND role='advisor' AND active=1;
   cap:=s.advisor_limit;
 ELSE
   SELECT count(*) INTO used FROM nexo.records WHERE workspace_id=NEW.workspace_id AND kind=resource;
   cap:=CASE WHEN resource='clients' THEN s.client_limit ELSE s.property_limit END;
 END IF;
 IF used>=cap THEN RAISE EXCEPTION 'Subscription quota reached' USING ERRCODE='NX402'; END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION nexo.check_subscription_growth() FROM PUBLIC;
CREATE TRIGGER enforce_subscription_records BEFORE INSERT ON nexo.records
 FOR EACH ROW EXECUTE FUNCTION nexo.check_subscription_growth();
CREATE TRIGGER enforce_subscription_advisors BEFORE INSERT OR UPDATE OF active,role,workspace_id ON nexo.users
 FOR EACH ROW EXECUTE FUNCTION nexo.check_subscription_growth();

CREATE FUNCTION nexo.subscription_summary(p_token text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET row_security=off AS $$
DECLARE a record; s nexo.workspace_subscriptions%ROWTYPE; result jsonb; bucket date; counts jsonb; advisers bigint;
BEGIN
 SELECT * INTO a FROM nexo.resolve_crm_session(p_token);
 IF NOT FOUND THEN RAISE EXCEPTION 'Session unavailable' USING ERRCODE='NX401'; END IF;
 IF a.user_role<>'admin' THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE='NX403'; END IF;
 SELECT * INTO s FROM nexo.workspace_subscriptions WHERE workspace_id=a.workspace_id;
 IF NOT FOUND THEN RETURN jsonb_build_object('managed',false); END IF;
 bucket:=date_trunc('month',statement_timestamp() AT TIME ZONE 'UTC')::date;
 SELECT count(*) INTO advisers FROM nexo.users WHERE workspace_id=a.workspace_id AND role='advisor' AND active=1;
 SELECT jsonb_build_object('clients',count(*) FILTER(WHERE kind='clients'),'properties',count(*) FILTER(WHERE kind='properties'),'advisors',advisers)
 INTO counts FROM nexo.records WHERE workspace_id=a.workspace_id AND kind IN ('clients','properties');
 SELECT jsonb_build_object('analysisAttempts',COALESCE(u.attempts,0),'analysisCharacters',COALESCE(u.characters,0),
 'providerReserved',COALESCE(p.reserved,0),'providerMeasured',COALESCE(p.measured,0),
 'transcriptionCalls',COALESCE(t.calls,0),'transcriptionBytes',COALESCE(t.bytes,0))
 INTO result FROM nexo.workspaces w LEFT JOIN nexo.ai_monthly_usage u ON u.workspace_id=w.id AND u.period=bucket
 LEFT JOIN nexo.ai_provider_monthly p ON p.workspace_id=w.id AND p.period=bucket
 LEFT JOIN nexo.transcription_usage t ON t.workspace_id=w.id AND t.period=bucket WHERE w.id=a.workspace_id;
 RETURN jsonb_build_object('managed',true,'planCode',s.plan_code,'status',s.status,'period',bucket,
 'counts',counts,'limits',jsonb_build_object('advisors',s.advisor_limit,'clients',s.client_limit,'properties',s.property_limit,
 'analysisAttempts',s.analysis_attempts,'analysisCharacters',s.analysis_characters,'providerBudget',s.provider_budget,
 'transcriptionCalls',s.transcription_calls,'transcriptionBytes',s.transcription_bytes),
 'subscriptionAllowsAi',s.status='active','usage',result,'basis','technical_allowances_not_invoice');
END;
$$;
REVOKE ALL ON FUNCTION nexo.subscription_summary(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION nexo.subscription_summary(text) TO nexo_crm_reader;
