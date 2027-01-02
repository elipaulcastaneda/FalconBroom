-- Add lease renewal and operator-reviewed recovery without granting the
-- service role the experimental SQL function that deletes auth.users directly.
CREATE OR REPLACE FUNCTION public.falconbroom_reserve_deletion_without_storage(
  p_user_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
AS $$
BEGIN
  IF p_user_id IS NULL THEN RAISE EXCEPTION 'A user ID is required'; END IF;
  LOCK TABLE storage.buckets, storage.objects IN SHARE ROW EXCLUSIVE MODE;
  IF row_security_active('storage.buckets'::regclass)
     OR row_security_active('storage.objects'::regclass) THEN
    RAISE EXCEPTION 'Storage inventory must not be filtered';
  END IF;
  IF EXISTS (SELECT 1 FROM storage.buckets)
     OR EXISTS (SELECT 1 FROM storage.objects) THEN
    RETURN 'storage_review_required';
  END IF;
  RETURN public.falconbroom_reserve_account_deletion(p_user_id);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_deletion_before_auth(
  p_job_id uuid, p_lease_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
  outcome text;
BEGIN
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp() AND database_deleted
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Deletion job lease is invalid'; END IF;

  LOCK TABLE storage.buckets, storage.objects IN SHARE ROW EXCLUSIVE MODE;
  IF row_security_active('storage.buckets'::regclass)
     OR row_security_active('storage.objects'::regclass) THEN
    RAISE EXCEPTION 'Storage inventory must not be filtered';
  END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = job.user_id
  ) THEN
    RAISE EXCEPTION 'Account deletion reservation is required';
  END IF;

  outcome := CASE
    WHEN EXISTS (SELECT 1 FROM storage.buckets)
      OR EXISTS (SELECT 1 FROM storage.objects) THEN 'storage_review_required'
    WHEN public.falconbroom_account_has_shared_data(job.user_id)
      THEN 'shared_data_review_required'
    ELSE 'ready_for_auth'
  END;
  IF job.lease_until <= clock_timestamp() THEN
    RAISE EXCEPTION 'Deletion job lease is invalid';
  END IF;
  IF outcome <> 'ready_for_auth' THEN
    UPDATE public.falconbroom_deletion_jobs
    SET status = 'needs_review', last_error = outcome,
        lease_id = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE id = job.id;
  END IF;
  RETURN outcome;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_renew_deletion_job(
  p_job_id uuid, p_lease_id uuid)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  UPDATE public.falconbroom_deletion_jobs
  SET lease_until = clock_timestamp() + interval '5 minutes',
      updated_at = clock_timestamp()
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp();
  RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_resume_deletion_job(
  p_job_id uuid, p_recovery_hash text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, auth, pg_temp
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
  reservation_result text;
BEGIN
  IF p_job_id IS NULL OR p_recovery_hash IS NULL
     OR p_recovery_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'A valid deletion job and recovery hash are required';
  END IF;

  LOCK TABLE storage.buckets, storage.objects IN SHARE ROW EXCLUSIVE MODE;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND recovery_hash = p_recovery_hash
  FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF job.status <> 'needs_review' THEN RETURN job.status; END IF;
  IF NOT EXISTS (SELECT 1 FROM auth.users WHERE id = job.user_id) THEN
    RETURN 'auth_review_required';
  END IF;
  IF row_security_active('storage.buckets'::regclass)
     OR row_security_active('storage.objects'::regclass) THEN
    RAISE EXCEPTION 'Storage inventory must not be filtered';
  END IF;
  IF EXISTS (SELECT 1 FROM storage.buckets)
     OR EXISTS (SELECT 1 FROM storage.objects) THEN
    RETURN 'storage_review_required';
  END IF;

  reservation_result := public.falconbroom_reserve_account_deletion(job.user_id);
  IF reservation_result <> 'reserved' THEN RETURN reservation_result; END IF;
  IF public.falconbroom_account_has_shared_data(job.user_id) THEN
    RETURN 'shared_data_review_required';
  END IF;

  UPDATE public.falconbroom_deletion_jobs
  SET status = 'ready', last_error = NULL, lease_id = NULL, lease_until = NULL,
      retry_after = clock_timestamp(), updated_at = clock_timestamp()
  WHERE id = job.id AND status = 'needs_review';
  RETURN CASE WHEN FOUND THEN 'ready' ELSE 'needs_review' END;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_find_deletion_job(
  p_user_id uuid, p_recovery_hash text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
BEGIN
  IF p_user_id IS NULL OR p_recovery_hash IS NULL
     OR p_recovery_hash !~ '^[0-9a-f]{64}$' THEN
    RETURN NULL;
  END IF;
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE user_id = p_user_id;
  IF NOT FOUND OR job.recovery_hash <> p_recovery_hash THEN RETURN NULL; END IF;
  RETURN jsonb_build_object(
    'job_id', job.id,
    'status', job.status,
    'database_deleted', job.database_deleted
  );
END;
$$;

REVOKE ALL ON FUNCTION public.falconbroom_renew_deletion_job(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_resume_deletion_job(uuid, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_find_deletion_job(uuid, text)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.falconbroom_renew_deletion_job(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_resume_deletion_job(uuid, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_find_deletion_job(uuid, text)
  TO service_role;

COMMENT ON FUNCTION public.falconbroom_resume_deletion_job(uuid, text) IS
  'Service-role-only, operator-reviewed retry. It resumes only after rechecking account, shared-data, reservation, and no-Storage conditions.';
