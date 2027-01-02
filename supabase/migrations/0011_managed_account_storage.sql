CREATE TABLE public.falconbroom_account_storage_objects (
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE RESTRICT,
  bucket_id text NOT NULL CHECK (bucket_id = 'falconbroom-account-data'),
  object_name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (bucket_id, object_name),
  CHECK (object_name LIKE user_id::text || '/%')
);

CREATE TABLE public.falconbroom_account_storage_write_leases (
  lease_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE RESTRICT,
  bucket_id text NOT NULL CHECK (bucket_id = 'falconbroom-account-data'),
  object_name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (bucket_id, object_name),
  CHECK (object_name LIKE user_id::text || '/%')
);

ALTER TABLE public.falconbroom_account_storage_objects ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.falconbroom_account_storage_write_leases ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.falconbroom_account_storage_objects FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON public.falconbroom_account_storage_write_leases FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.falconbroom_storage_name_is_safe(
  p_user_id uuid, p_bucket_id text, p_object_name text)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $$
  SELECT p_user_id IS NOT NULL
    AND p_bucket_id = 'falconbroom-account-data'
    AND p_object_name ~ (
      '^' || p_user_id::text || '/[A-Za-z0-9][A-Za-z0-9._/-]{0,511}$'
    )
    AND p_object_name !~ '(^|/)\.\.?(/|$)'
    AND p_object_name !~ '//'
    AND p_object_name !~ '/$'
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_account_storage_inventory_safe()
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
BEGIN
  IF row_security_active('storage.buckets'::regclass)
     OR row_security_active('storage.objects'::regclass) THEN
    RETURN false;
  END IF;
  IF EXISTS (
    SELECT 1 FROM storage.buckets
    WHERE id <> 'falconbroom-account-data' OR public
  ) THEN
    RETURN false;
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_objects o
    WHERE NOT public.falconbroom_storage_name_is_safe(o.user_id, o.bucket_id, o.object_name)
  ) THEN
    RETURN false;
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_write_leases l
    WHERE NOT public.falconbroom_storage_name_is_safe(l.user_id, l.bucket_id, l.object_name)
  ) THEN
    RETURN false;
  END IF;
  IF EXISTS (
    SELECT 1
    FROM storage.objects o
    LEFT JOIN public.falconbroom_account_storage_objects tracked
      ON tracked.bucket_id = o.bucket_id AND tracked.object_name = o.name
    LEFT JOIN public.falconbroom_account_storage_write_leases pending
      ON pending.bucket_id = o.bucket_id AND pending.object_name = o.name
    WHERE tracked.object_name IS NULL AND pending.object_name IS NULL
  ) THEN
    RETURN false;
  END IF;
  RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_begin_account_storage_write(
  p_user_id uuid, p_bucket_id text, p_object_name text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, auth, pg_temp
SET row_security = off
AS $$
DECLARE
  new_lease uuid;
BEGIN
  IF NOT public.falconbroom_storage_name_is_safe(p_user_id, p_bucket_id, p_object_name) THEN
    RAISE EXCEPTION 'Invalid managed Storage object path';
  END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF NOT EXISTS (SELECT 1 FROM auth.users WHERE id = p_user_id) THEN
    RAISE EXCEPTION 'Account not found';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id
  ) THEN
    RETURN jsonb_build_object('status', 'deletion_pending');
  END IF;
  IF NOT public.falconbroom_account_storage_inventory_safe() THEN
    RETURN jsonb_build_object('status', 'storage_review_required');
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM storage.buckets
    WHERE id = p_bucket_id AND public = false
  ) THEN
    RETURN jsonb_build_object('status', 'storage_bucket_unavailable');
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_objects
    WHERE bucket_id = p_bucket_id AND object_name = p_object_name
  ) OR EXISTS (
    SELECT 1 FROM storage.objects
    WHERE bucket_id = p_bucket_id AND name = p_object_name
  ) THEN
    RETURN jsonb_build_object('status', 'object_exists');
  END IF;
  INSERT INTO public.falconbroom_account_storage_write_leases
    (user_id, bucket_id, object_name)
  VALUES (p_user_id, p_bucket_id, p_object_name)
  RETURNING lease_id INTO new_lease;
  RETURN jsonb_build_object('status', 'started', 'lease_id', new_lease);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_finish_account_storage_write(
  p_user_id uuid, p_lease_id uuid)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  lease public.falconbroom_account_storage_write_leases%ROWTYPE;
  object_exists boolean;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO lease
  FROM public.falconbroom_account_storage_write_leases
  WHERE lease_id = p_lease_id AND user_id = p_user_id
  FOR UPDATE;
  IF NOT FOUND OR EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id
  ) THEN
    RETURN false;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM storage.objects
    WHERE bucket_id = lease.bucket_id AND name = lease.object_name
  ) THEN
    RETURN false;
  END IF;
  INSERT INTO public.falconbroom_account_storage_objects (user_id, bucket_id, object_name)
  VALUES (lease.user_id, lease.bucket_id, lease.object_name);
  DELETE FROM public.falconbroom_account_storage_write_leases WHERE lease_id = lease.lease_id;
  RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_abort_account_storage_write(
  p_user_id uuid, p_lease_id uuid)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  lease public.falconbroom_account_storage_write_leases%ROWTYPE;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO lease
  FROM public.falconbroom_account_storage_write_leases
  WHERE lease_id = p_lease_id AND user_id = p_user_id
  FOR UPDATE;
  IF NOT FOUND THEN RETURN false; END IF;
  IF EXISTS (
    SELECT 1 FROM storage.objects
    WHERE bucket_id = lease.bucket_id AND name = lease.object_name
  ) THEN
    RETURN false;
  END IF;
  DELETE FROM public.falconbroom_account_storage_write_leases WHERE lease_id = lease.lease_id;
  RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_review_account_storage_write(
  p_lease_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  lease public.falconbroom_account_storage_write_leases%ROWTYPE;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT * INTO lease
  FROM public.falconbroom_account_storage_write_leases
  WHERE lease_id = p_lease_id
  FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = lease.user_id
  ) THEN
    RETURN 'deletion_pending';
  END IF;
  SELECT EXISTS (
    SELECT 1 FROM storage.objects
    WHERE bucket_id = lease.bucket_id AND name = lease.object_name
  ) INTO object_exists;
  IF object_exists THEN
    INSERT INTO public.falconbroom_account_storage_objects (user_id, bucket_id, object_name)
    VALUES (lease.user_id, lease.bucket_id, lease.object_name);
  END IF;
  DELETE FROM public.falconbroom_account_storage_write_leases WHERE lease_id = lease.lease_id;
  RETURN CASE WHEN object_exists THEN 'registered' ELSE 'released' END;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_list_deletion_storage_objects(
  p_job_id uuid, p_lease_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
  result jsonb;
BEGIN
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp()
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Deletion job lease is invalid'; END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF NOT EXISTS (
    SELECT 1 FROM public.falconbroom_deletion_reservations WHERE user_id = job.user_id
  ) THEN
    RAISE EXCEPTION 'Account deletion reservation is required';
  END IF;
  IF NOT public.falconbroom_account_storage_inventory_safe() THEN
    UPDATE public.falconbroom_deletion_jobs
    SET status = 'needs_review', last_error = 'storage_review_required',
        lease_id = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE id = job.id;
    RETURN jsonb_build_object('status', 'storage_review_required');
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_write_leases
    WHERE user_id = job.user_id
  ) THEN
    UPDATE public.falconbroom_deletion_jobs
    SET status = 'needs_review', last_error = 'storage_writes_pending',
        lease_id = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE id = job.id;
    RETURN jsonb_build_object('status', 'storage_writes_pending');
  END IF;
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'bucket_id', bucket_id, 'object_name', object_name
  ) ORDER BY object_name), '[]'::jsonb)
  INTO result
  FROM public.falconbroom_account_storage_objects
  WHERE user_id = job.user_id;
  RETURN jsonb_build_object('status', 'ready', 'objects', result);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_forget_deletion_storage_object(
  p_job_id uuid, p_lease_id uuid, p_bucket_id text, p_object_name text)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  job public.falconbroom_deletion_jobs%ROWTYPE;
BEGIN
  SELECT * INTO job FROM public.falconbroom_deletion_jobs
  WHERE id = p_job_id AND status = 'processing' AND lease_id = p_lease_id
    AND lease_until > clock_timestamp()
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Deletion job lease is invalid'; END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  IF EXISTS (
    SELECT 1 FROM storage.objects
    WHERE bucket_id = p_bucket_id AND name = p_object_name
  ) THEN
    RETURN false;
  END IF;
  DELETE FROM public.falconbroom_account_storage_objects
  WHERE user_id = job.user_id AND bucket_id = p_bucket_id AND object_name = p_object_name;
  RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_reserve_deletion_without_storage(p_user_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
BEGIN
  IF p_user_id IS NULL THEN RAISE EXCEPTION 'A user ID is required'; END IF;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  LOCK TABLE storage.buckets, storage.objects IN SHARE ROW EXCLUSIVE MODE;
  IF row_security_active('storage.buckets'::regclass)
     OR row_security_active('storage.objects'::regclass) THEN
    RAISE EXCEPTION 'Storage inventory must not be filtered';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_write_leases WHERE user_id = p_user_id
  ) THEN
    RETURN 'storage_writes_pending';
  END IF;
  IF NOT public.falconbroom_account_storage_inventory_safe() THEN
    RETURN 'storage_review_required';
  END IF;
  RETURN public.falconbroom_reserve_account_deletion(p_user_id);
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_delete_reserved_user_data(p_user_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
AS $$
DECLARE
  reserved_at timestamptz;
  deletion_result jsonb;
BEGIN
  IF p_user_id IS NULL THEN RAISE EXCEPTION 'A user ID is required'; END IF;
  LOCK TABLE public.teams, public.team_members, public.uploads, public.explanations
    IN SHARE ROW EXCLUSIVE MODE;
  LOCK TABLE storage.buckets, storage.objects IN SHARE ROW EXCLUSIVE MODE;
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  SELECT created_at INTO reserved_at
  FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'Account deletion reservation is required'; END IF;
  IF NOT public.falconbroom_account_storage_inventory_safe()
     OR EXISTS (
       SELECT 1 FROM public.falconbroom_account_storage_write_leases WHERE user_id = p_user_id
     )
     OR EXISTS (
       SELECT 1 FROM public.falconbroom_account_storage_objects WHERE user_id = p_user_id
     )
     OR EXISTS (
       SELECT 1 FROM storage.objects
       WHERE bucket_id = 'falconbroom-account-data'
         AND name LIKE p_user_id::text || '/%'
     ) THEN
    RETURN 'storage_review_required';
  END IF;
  IF public.falconbroom_account_has_shared_data(p_user_id) THEN
    RETURN 'shared_data_review_required';
  END IF;
  DELETE FROM public.falconbroom_deletion_reservations WHERE user_id = p_user_id;
  deletion_result := public.falconbroom_delete_user_data(p_user_id);
  IF deletion_result IS DISTINCT FROM '{"storage_objects":[]}'::jsonb THEN
    RAISE EXCEPTION 'Unexpected Storage objects during account deletion';
  END IF;
  INSERT INTO public.falconbroom_deletion_reservations (user_id, created_at)
    VALUES (p_user_id, reserved_at);
  RETURN 'completed';
END;
$$;

CREATE OR REPLACE FUNCTION public.falconbroom_deletion_before_auth(
  p_job_id uuid, p_lease_id uuid)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, pg_temp
SET row_security = off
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
    WHEN NOT public.falconbroom_account_storage_inventory_safe()
      OR EXISTS (
        SELECT 1 FROM public.falconbroom_account_storage_write_leases
        WHERE user_id = job.user_id
      )
      OR EXISTS (
        SELECT 1 FROM public.falconbroom_account_storage_objects
        WHERE user_id = job.user_id
      )
      OR EXISTS (
        SELECT 1 FROM storage.objects
        WHERE bucket_id = 'falconbroom-account-data'
          AND name LIKE job.user_id::text || '/%'
      ) THEN 'storage_review_required'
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

CREATE OR REPLACE FUNCTION public.falconbroom_resume_deletion_job(
  p_job_id uuid, p_recovery_hash text)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, storage, auth, pg_temp
SET row_security = off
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
  IF NOT public.falconbroom_account_storage_inventory_safe() THEN
    RETURN 'storage_review_required';
  END IF;
  IF EXISTS (
    SELECT 1 FROM public.falconbroom_account_storage_write_leases WHERE user_id = job.user_id
  ) THEN
    RETURN 'storage_writes_pending';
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

REVOKE ALL ON FUNCTION public.falconbroom_storage_name_is_safe(uuid, text, text)
  FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.falconbroom_account_storage_inventory_safe()
  FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.falconbroom_begin_account_storage_write(uuid, text, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_finish_account_storage_write(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_abort_account_storage_write(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_review_account_storage_write(uuid)
  FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.falconbroom_list_deletion_storage_objects(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_forget_deletion_storage_object(uuid, uuid, text, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_reserve_deletion_without_storage(uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_delete_reserved_user_data(uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_deletion_before_auth(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.falconbroom_resume_deletion_job(uuid, text)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.falconbroom_begin_account_storage_write(uuid, text, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_finish_account_storage_write(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_abort_account_storage_write(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_list_deletion_storage_objects(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_forget_deletion_storage_object(uuid, uuid, text, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_reserve_deletion_without_storage(uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_delete_reserved_user_data(uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_deletion_before_auth(uuid, uuid)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_resume_deletion_job(uuid, text)
  TO service_role;
GRANT EXECUTE ON FUNCTION public.falconbroom_review_account_storage_write(uuid)
  TO postgres;

COMMENT ON FUNCTION public.falconbroom_begin_account_storage_write(uuid, text, text) IS
  'Service-role-only, durable write lease. Every managed Storage upload must acquire and finalize this lease; deletion refuses accounts with unresolved leases.';
COMMENT ON FUNCTION public.falconbroom_review_account_storage_write(uuid) IS
  'Postgres-operator-only recovery after confirming an upload request is no longer in flight. Registers an existing object or releases an absent-object lease.';
