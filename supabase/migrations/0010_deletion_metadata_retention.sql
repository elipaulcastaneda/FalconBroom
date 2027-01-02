CREATE OR REPLACE FUNCTION public.falconbroom_purge_completed_deletion_jobs()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, auth, pg_temp
AS $$
DECLARE
  removed integer;
BEGIN
  PERFORM pg_advisory_xact_lock(189487503, 14469988);
  LOCK TABLE public.falconbroom_deletion_jobs,
    public.falconbroom_deletion_reservations IN SHARE ROW EXCLUSIVE MODE;

  DELETE FROM public.falconbroom_deletion_reservations r
  USING public.falconbroom_deletion_jobs j
  WHERE r.user_id = j.user_id
    AND j.status = 'completed'
    AND j.updated_at <= clock_timestamp() - interval '30 days'
    AND NOT EXISTS (SELECT 1 FROM auth.users u WHERE u.id = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.teams t WHERE t.owner = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.team_members tm WHERE tm.user_id = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.uploads u WHERE u.owner = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.explanations e WHERE e.author = j.user_id);

  DELETE FROM public.falconbroom_deletion_jobs j
  WHERE j.status = 'completed'
    AND j.updated_at <= clock_timestamp() - interval '30 days'
    AND NOT EXISTS (SELECT 1 FROM auth.users u WHERE u.id = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.teams t WHERE t.owner = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.team_members tm WHERE tm.user_id = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.uploads u WHERE u.owner = j.user_id)
    AND NOT EXISTS (SELECT 1 FROM public.explanations e WHERE e.author = j.user_id);
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END;
$$;

REVOKE ALL ON FUNCTION public.falconbroom_purge_completed_deletion_jobs()
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.falconbroom_purge_completed_deletion_jobs()
  TO service_role;

COMMENT ON FUNCTION public.falconbroom_purge_completed_deletion_jobs() IS
  'Purges completed deletion-job metadata and its reservation after 30 days, only when the Auth user and covered application rows are absent.';
