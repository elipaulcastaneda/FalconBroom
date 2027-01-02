CREATE TABLE public.falconbroom_billing_providers (
  provider text PRIMARY KEY CHECK (provider ~ '^[a-z][a-z0-9_-]{0,31}$'),
  enabled boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE public.falconbroom_billing_subscriptions (
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE RESTRICT,
  provider text NOT NULL REFERENCES public.falconbroom_billing_providers(provider),
  provider_subscription_id text NOT NULL
    CHECK (length(provider_subscription_id) BETWEEN 1 AND 255
      AND provider_subscription_id !~ '[[:cntrl:]]'),
  provider_customer_id text
    CHECK (provider_customer_id IS NULL OR
      (length(provider_customer_id) BETWEEN 1 AND 255
        AND provider_customer_id !~ '[[:cntrl:]]')),
  status text NOT NULL CHECK (status IN (
    'active', 'trialing', 'past_due', 'unpaid', 'incomplete',
    'cancel_pending', 'cancelled', 'expired', 'incomplete_expired', 'unknown'
  )),
  cancel_at_period_end boolean NOT NULL DEFAULT false,
  current_period_end timestamptz,
  last_synced_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (provider, provider_subscription_id)
);

CREATE TABLE public.falconbroom_billing_account_checks (
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE RESTRICT,
  provider text NOT NULL REFERENCES public.falconbroom_billing_providers(provider),
  status text NOT NULL CHECK (status IN ('clear', 'review_required')),
  checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (user_id, provider)
);

CREATE OR REPLACE FUNCTION public.falconbroom_guard_billing_provider_configuration()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF TG_OP = 'DELETE' THEN
    IF OLD.enabled AND EXISTS (
      SELECT 1 FROM public.falconbroom_deletion_jobs
      WHERE status <> 'completed'
    ) THEN
      RAISE EXCEPTION 'Billing provider configuration cannot change during account deletion';
    END IF;
    RETURN OLD;
  END IF;
  IF (TG_OP = 'INSERT' AND NEW.enabled)
     OR (TG_OP = 'UPDATE' AND NEW.enabled IS DISTINCT FROM OLD.enabled) THEN
    IF EXISTS (
      SELECT 1 FROM public.falconbroom_deletion_jobs
      WHERE status <> 'completed'
    ) THEN
      RAISE EXCEPTION 'Billing provider configuration cannot change during account deletion';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER falconbroom_billing_provider_configuration_guard
  BEFORE INSERT OR UPDATE OR DELETE ON public.falconbroom_billing_providers
  FOR EACH ROW EXECUTE FUNCTION public.falconbroom_guard_billing_provider_configuration();

ALTER TABLE public.falconbroom_billing_providers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.falconbroom_billing_subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.falconbroom_billing_account_checks ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.falconbroom_billing_providers,
  public.falconbroom_billing_subscriptions,
  public.falconbroom_billing_account_checks
  FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.falconbroom_guard_billing_write()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF TG_OP = 'UPDATE' AND NEW.user_id <> OLD.user_id THEN
    RAISE EXCEPTION 'Billing record ownership and provider identity are immutable';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations
    WHERE user_id = NEW.user_id
  ) THEN
    RAISE EXCEPTION 'Account deletion reservation prevents billing changes';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER falconbroom_billing_subscriptions_write_guard
  BEFORE INSERT OR UPDATE ON public.falconbroom_billing_subscriptions
  FOR EACH ROW EXECUTE FUNCTION public.falconbroom_guard_billing_write();

CREATE TRIGGER falconbroom_billing_account_checks_write_guard
  BEFORE INSERT OR UPDATE ON public.falconbroom_billing_account_checks
  FOR EACH ROW EXECUTE FUNCTION public.falconbroom_guard_billing_write();

CREATE OR REPLACE FUNCTION public.falconbroom_billing_deletion_status(p_user_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
BEGIN
  IF p_user_id IS NULL THEN RAISE EXCEPTION 'A user ID is required'; END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_billing_subscriptions
    WHERE user_id = p_user_id
      AND status NOT IN ('cancelled', 'expired', 'incomplete_expired')
  ) THEN
    RETURN 'billing_review_required';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations
    WHERE user_id = p_user_id
  ) AND EXISTS (
    SELECT 1
    FROM public.falconbroom_billing_providers provider
    LEFT JOIN public.falconbroom_billing_account_checks checked
      ON checked.provider = provider.provider AND checked.user_id = p_user_id
    WHERE provider.enabled
      AND (
        checked.status IS DISTINCT FROM 'clear'
        OR checked.checked_at < clock_timestamp() - interval '15 minutes'
      )
  ) THEN
    RETURN 'billing_review_required';
  END IF;
  RETURN 'ready';
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_upsert_billing_subscription(
  p_user_id uuid,
  p_provider text,
  p_provider_subscription_id text,
  p_provider_customer_id text,
  p_status text,
  p_cancel_at_period_end boolean,
  p_current_period_end timestamptz)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, auth, pg_temp
SET row_security = off
AS $$
DECLARE
  existing_user uuid;
BEGIN
  IF p_user_id IS NULL OR p_provider IS NULL
     OR p_provider !~ '^[a-z][a-z0-9_-]{0,31}$'
     OR p_provider_subscription_id IS NULL
     OR length(p_provider_subscription_id) NOT BETWEEN 1 AND 255
     OR p_provider_subscription_id ~ '[[:cntrl:]]'
     OR (p_provider_customer_id IS NOT NULL AND (
       length(p_provider_customer_id) NOT BETWEEN 1 AND 255
       OR p_provider_customer_id ~ '[[:cntrl:]]'
     ))
     OR p_status NOT IN (
       'active', 'trialing', 'past_due', 'unpaid', 'incomplete',
       'cancel_pending', 'cancelled', 'expired', 'incomplete_expired', 'unknown'
     )
     OR p_cancel_at_period_end IS NULL THEN
    RAISE EXCEPTION 'Invalid normalized billing subscription state';
  END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_billing_providers
    WHERE provider = p_provider AND enabled
  ) THEN
    RAISE EXCEPTION 'Billing provider is not enabled';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id
  ) THEN
    RETURN 'deletion_pending';
  END IF;
  SELECT user_id INTO existing_user
  FROM public.falconbroom_billing_subscriptions
  WHERE provider = p_provider
    AND provider_subscription_id = p_provider_subscription_id
  FOR UPDATE;
  IF FOUND AND existing_user <> p_user_id THEN
    RAISE EXCEPTION 'Billing subscription is already linked to another account';
  END IF;
  INSERT INTO public.falconbroom_billing_subscriptions (
    user_id, provider, provider_subscription_id, provider_customer_id,
    status, cancel_at_period_end, current_period_end, last_synced_at
  ) VALUES (
    p_user_id, p_provider, p_provider_subscription_id, p_provider_customer_id,
    p_status, p_cancel_at_period_end, p_current_period_end, clock_timestamp()
  )
  ON CONFLICT (provider, provider_subscription_id) DO UPDATE SET
    provider_customer_id = EXCLUDED.provider_customer_id,
    status = EXCLUDED.status,
    cancel_at_period_end = EXCLUDED.cancel_at_period_end,
    current_period_end = EXCLUDED.current_period_end,
    last_synced_at = EXCLUDED.last_synced_at;
  INSERT INTO public.falconbroom_billing_account_checks (user_id, provider, status, checked_at)
  VALUES (p_user_id, p_provider, 'review_required', clock_timestamp())
  ON CONFLICT (user_id, provider) DO UPDATE SET
    status = 'review_required', checked_at = EXCLUDED.checked_at;
  RETURN 'updated';
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_record_billing_account_check(
  p_user_id uuid, p_provider text, p_status text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
  effective_status text;
BEGIN
  IF p_user_id IS NULL OR p_provider IS NULL
     OR p_status NOT IN ('clear', 'review_required') THEN
    RAISE EXCEPTION 'Invalid billing account check';
  END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_billing_providers
    WHERE provider = p_provider AND enabled
  ) THEN
    RAISE EXCEPTION 'Billing provider is not enabled';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id
  ) THEN
    RETURN 'deletion_pending';
  END IF;
  effective_status := p_status;
  IF p_status = 'clear' AND EXISTS (
    SELECT 1 FROM public.falconbroom_billing_subscriptions
    WHERE user_id = p_user_id AND provider = p_provider
      AND status NOT IN ('cancelled', 'expired', 'incomplete_expired')
  ) THEN
    effective_status := 'review_required';
  END IF;
  INSERT INTO public.falconbroom_billing_account_checks (user_id, provider, status, checked_at)
  VALUES (p_user_id, p_provider, effective_status, clock_timestamp())
  ON CONFLICT (user_id, provider) DO UPDATE SET
    status = EXCLUDED.status, checked_at = EXCLUDED.checked_at;
  RETURN effective_status;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_create_deletion_job_guarded(
  p_user_id uuid, p_recovery_hash text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
  existing_hash text;
  billing_status text;
BEGIN
  IF p_user_id IS NULL THEN RAISE EXCEPTION 'A user ID is required'; END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT recovery_hash INTO existing_hash
  FROM public.falconbroom_deletion_jobs WHERE user_id = p_user_id FOR UPDATE;
  IF FOUND THEN
    IF existing_hash <> p_recovery_hash THEN
      RETURN jsonb_build_object('status', 'recovery_review_required');
    END IF;
    RETURN public.falconbroom_create_deletion_job(p_user_id, p_recovery_hash);
  END IF;
  billing_status := public.falconbroom_billing_deletion_status(p_user_id);
  IF billing_status <> 'ready' THEN
    RETURN jsonb_build_object('status', 'billing_review_required');
  END IF;
  RETURN public.falconbroom_create_deletion_job(p_user_id, p_recovery_hash);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_resume_deletion_job_guarded(
  p_job_id uuid, p_recovery_hash text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
BEGIN
  IF p_job_id IS NULL OR p_recovery_hash IS NULL
     OR p_recovery_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'A valid deletion job and recovery hash are required';
  END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND recovery_hash = p_recovery_hash FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF job.status <> 'needs_review' THEN RETURN job.status; END IF;
  IF public.falconbroom_billing_deletion_status(job.user_id) <> 'ready' THEN
    RETURN 'billing_review_required';
  END IF;
  RETURN public.falconbroom_resume_deletion_job(p_job_id, p_recovery_hash);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_clear_terminal_billing_records(
  p_job_id uuid, p_lease_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp() AND database_deleted
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Deletion job lease is invalid'; END IF;
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = job.user_id
  ) THEN
    RAISE EXCEPTION 'Account deletion reservation is required';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_billing_subscriptions
    WHERE user_id = job.user_id
      AND status NOT IN ('cancelled', 'expired', 'incomplete_expired')
  ) THEN
    UPDATE public.falconbroom_deletion_jobs
    SET status = 'needs_review', last_error = 'billing_review_required',
        lease_id = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE id = job.id;
    RETURN 'billing_review_required';
  END IF;
  DELETE FROM public.falconbroom_billing_subscriptions WHERE user_id = job.user_id;
  DELETE FROM public.falconbroom_billing_account_checks WHERE user_id = job.user_id;
  RETURN 'completed';
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_billing_deletion_before_auth(
  p_job_id uuid, p_lease_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp() AND database_deleted
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Deletion job lease is invalid'; END IF;
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = job.user_id
  ) THEN
    RAISE EXCEPTION 'Account deletion reservation is required';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_billing_subscriptions
      WHERE user_id = job.user_id
  ) OR EXISTS (
    SELECT 1 FROM public.falconbroom_billing_account_checks
      WHERE user_id = job.user_id
  ) THEN
    UPDATE public.falconbroom_deletion_jobs
    SET status = 'needs_review', last_error = 'billing_review_required',
        lease_id = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE id = job.id;
    RETURN 'billing_review_required';
  END IF;
  RETURN 'ready_for_auth';
END;
$$;

REVOKE ALL ON FUNCTION public.falconbroom_guard_billing_write()
  FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.falconbroom_guard_billing_provider_configuration()
  FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.falconbroom_billing_deletion_status(uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_upsert_billing_subscription(
  uuid, text, text, text, text, boolean, timestamptz)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_record_billing_account_check(uuid, text, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_create_deletion_job_guarded(uuid, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_resume_deletion_job_guarded(uuid, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_clear_terminal_billing_records(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_billing_deletion_before_auth(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.falconbroom_billing_deletion_status(uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_upsert_billing_subscription(
  uuid, text, text, text, text, boolean, timestamptz)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_record_billing_account_check(uuid, text, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_create_deletion_job_guarded(uuid, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_resume_deletion_job_guarded(uuid, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_clear_terminal_billing_records(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_billing_deletion_before_auth(uuid, uuid)
  TO service_role;

COMMENT ON TABLE public.falconbroom_billing_subscriptions IS
  'Provider-neutral subscription identifiers and normalized lifecycle state only; never store payment credentials or card data here.';
COMMENT ON TABLE public.falconbroom_billing_account_checks IS
  'A provider adapter must record an authoritative clear/review result; deletion requires a recent clear result for every enabled provider.';
COMMENT ON FUNCTION public.falconbroom_create_deletion_job_guarded(uuid, text) IS
  'Atomically checks subscription lifecycle state and reserves deletion; enabled providers require a fresh authoritative clear result.';
