# Supabase schema and migrations for FalconBroom

This folder contains SQL to provision core tables and Row-Level Security (RLS) policies for Supabase/Postgres.

## Account-deletion release gate

Use the detailed [account-deletion release test plan](../docs/account-deletion-release-test-plan.md)
for disposable-project setup, end-to-end cases, and the production go/no-go
checklist.

The browser API now has an opt-in deletion path connected to the Edge Function
job queue and its Auth-last worker. It remains disabled unless the API and Edge
Function are explicitly configured for the exact same Supabase project, a
supported Storage mode, and the encrypted cloud vault and persistent worker
are ready. `permanently_disabled` is valid only while the project remains
bucket/object-free. `managed` is valid only with the private
`falconbroom-account-data` bucket and the additive registry/write-lease
controls in migration `0011`. The browser UI remains disabled by default. Do
not set the enablement flag or expose the route to customers until hosted tests
in a disposable project pass. The legacy administrator-only Auth-delete
endpoint and legacy Supabase job retries remain fail-closed.

Migrations `0009_deletion_recovery_and_auth_last.sql` and
`0010_deletion_metadata_retention.sql` and
`0011_managed_account_storage.sql` and
`0012_billing_deletion_lifecycle.sql` are additive; do not modify or reapply
existing migrations. They add recovery/lease functions, completed-job
retention, an opt-in managed-object registry with durable write leases, and a
provider-neutral billing lifecycle registry/deletion gate. Migration `0012`
does not connect a processor or handle payments. Keep the provider registry
empty until a provider-specific adapter can verify webhook signatures, perform
authoritative account checks, and synchronize normalized subscription states.
When a provider is enabled, deletion fails closed unless its account check is
clear and no non-terminal subscriptions exist; the check must be no older than
15 minutes when deletion starts. The persistent worker invokes the 30-day
metadata purge and independently removes expired helper-cleanup requests,
including for offline helpers. Database table locks last only for each
transaction.

The `permanently_disabled` setting is still an operator declaration, not a
general Storage write barrier: the project must remain bucket/object-free. In
`managed` mode, only the fixed private bucket is supported. Create that bucket
manually in the Supabase dashboard; do not enable client policies, signed
uploads, or direct client writes for it. The opt-in `account-storage` Edge
Function is the only supported upload path, and migration `0011` makes
untracked objects, unsafe inventory, and unresolved write leases stop
deletion for review. Neither mode is production-ready until its hosted write
fencing, crash recovery, Auth-last behavior, and other-user preservation have
passed the release plan. A preflight, empty inventory, or code flag is not
proof that out-of-band privileged writes are impossible. The API's
cross-process account lock is also limited to cooperating processes sharing
the same durable `/app/data` volume.

Files
- `migrations/0001_init.sql` — creates `teams`, `team_members`, `uploads`, `explanations`, helper functions, and RLS policies.
- `migrations/0002_account_deletion.sql` — adds service-role-only shared-data checking and deletion RPCs. The deletion RPC removes the user's FalconBroom rows and returns their owned Storage objects for deletion through the Storage API; it refuses to modify those rows when it detects shared team data or another person's (or an unknown author's) explanation on an owned upload.
- `migrations/0003_deletion_storage_review.sql` — extends the shared-data check to flag missing or ambiguously owned referenced Storage objects and other users' upload references to the account's objects. Since `uploads.storage_path` does not identify a bucket, matching names across buckets are treated conservatively.
- `migrations/0004_deletion_reservations.sql` — experimental service-role-only account reservations and guards for the four application tables. This is not a deletion service and does not freeze Storage or local desktop writes; do not use a reservation as permission to delete.
- `migrations/0005_reservation_recheck.sql` — rechecks covered shared data on a reservation retry, retaining the reservation if review is required. This does not prevent subsequent Storage writes.
- `migrations/0006_reserved_data_deletion.sql` and `0007_deletion_jobs.sql` — add reserved-data cleanup and the durable job/lease queue.
- `migrations/0008_atomic_no_storage_deletion.sql` — experimental direct Auth-row deletion function; it remains unavailable to `service_role` and is not used by the worker.
- `migrations/0009_deletion_recovery_and_auth_last.sql` — adds lease renewal and operator-reviewed recovery, and performs no-Storage checks under transaction-scoped catalog locks.
- `migrations/0010_deletion_metadata_retention.sql` — adds service-role-only 30-day cleanup for completed deletion-job metadata and its reservation, only when the Auth user and covered application rows are absent.
- `migrations/0011_managed_account_storage.sql` — adds the fixed-bucket object registry, write leases and deletion/recovery RPCs for the opt-in managed Storage path.
- `migrations/0012_billing_deletion_lifecycle.sql` — adds provider-neutral subscription/account-check state, service-role adapter RPCs, write barriers during deletion, and billing checks before job creation and Auth deletion. No processor is configured or connected by this migration.
- `functions/account-storage/` — opt-in API-mediated uploads to the fixed private bucket; current product upload flows still use the DigitalOcean-backed API volume.
- `config.toml` and `functions/delete-account/` — configure gateway JWT verification off for the function; its public mutation routes verify the Supabase bearer token and password, while worker-only operations require a separate secret. The browser API calls start; only the trusted worker secret can acknowledge local cleanup.

Test project preparation

Create a separate Supabase project and use only disposable test accounts and
synthetic data. Note its project reference and confirm email/password sign-in
is enabled. Do not deploy the code or apply these migrations to production.
The opt-in deletion path has not passed full hosted end-to-end verification;
use the detailed test plan and keep customer-facing flags disabled until the
actual Supabase Auth and Storage configuration has been verified.

Run the preflight unit tests locally with:

```powershell
node --test supabase\functions\delete-account\core.test.mjs
node --test supabase\functions\delete-account\jobs.test.mjs
node --test supabase\functions\delete-account\worker.test.mjs
node --test supabase\functions\delete-account\worker-http.test.mjs
node --test supabase\functions\delete-account\router.test.mjs
node --test supabase\functions\account-storage\write.test.mjs
node --test frontend\tests\accountDeletionMfa.test.mjs
python -m pytest tests\test_account_deletion_gate.py tests\test_account_deletion.py tests\test_local_folder_helper.py tests\test_local_folder_helper_service.py tests\test_workflow_worker.py tests\test_supabase_deletion_migration.py -q
```

Notes & next steps
- The migration assumes Supabase Auth is in use (references `auth.users`). Policies use `auth.uid()` and `auth.role()`.
- Browser and desktop Supabase account deletion remain disabled for customers. Environment variables alone do not prove the selected Storage-mode invariant or that the complete workflow is safe.
- The preflight authenticates the user, verifies the password with a separate short-lived Supabase session, and calls the shared-data check using server-side privileges. It is informational and does not authorize deletion. Deletion requires a recent TOTP or WebAuthn step-up (AAL2) when either factor is verified; phone-only MFA remains support-review-only. Supabase WebAuthn MFA is experimental in the installed SDK. Configure its relying-party ID/origins in the browser build, verify that the Supabase project supports it, and test enrollment and recent-step-up claims in a disposable project before release.
- The `0002` and `0003` checks only detect sharing represented by the covered tables and Storage object metadata; they cannot identify every form of sharing, bucket access policy, external service, or differently configured database. A preflight does not freeze writes. Migration `0011` coordinates only writes through FalconBroom's managed upload endpoint; the `permanently_disabled` mode and any out-of-band privileged writes remain external operational controls.
- Storage RLS policies alone are insufficient to freeze all writes: Supabase's [signed-upload implementation](https://github.com/supabase/storage/blob/d0461d8748fc0f8346a25d3743155e15aa3ce091/src/http/routes/object/uploadSignedObject.ts) uses a privileged database connection. The managed path uses durable write leases plus an object registry, but this does not fence signed uploads, direct service-role writes, or other integrations. Supabase [recommends against altering its Storage schema](https://supabase.com/docs/guides/storage/schema/design); never enable those out-of-band write paths for the managed bucket.
- Provision the private `falconbroom-account-data` bucket manually before enabling managed uploads. Set the `account-storage` Edge Function's `FALCONBROOM_ACCOUNT_STORAGE_ENABLED=1`, exact bucket name, and explicit allowed web origins. Its current fixed-bucket, service-mediated upload endpoint is opt-in and is not connected to existing product upload flows. Do not use the bucket for user-selected signed uploads or any unregistered write path. Hosted tests must prove that upload leases block account deletion while unresolved, registered objects are removed before covered database rows, and untracked objects pause for review.
- An ambiguous upload may leave a durable write lease. An operator with the database `postgres` role must first establish that the upload request is no longer in flight, then inspect the exact lease and bucket object. Only then may the operator call `SELECT public.falconbroom_review_account_storage_write('<lease-uuid>');`. The function returns `registered` if the object exists or `released` if it does not. Do not use it to bypass a live upload, a deletion reservation, or an untracked-object review; resume deletion through the normal recovery path only after ownership and state are clear.
- User-owned remote objects registered in this managed bucket are deleted by the account worker. This does not erase DigitalOcean volume snapshots, shared infrastructure snapshots, downloaded backup/export files, offline desktop workspaces, user-selected source/destination folders, or copies on devices that do not receive a cleanup request. Online paired helpers receive best-effort token-bound cleanup requests; they clear FalconBroom pairing/settings state only and do not delete user files. Never promise remote erasure of offline or downloaded copies.
- The API persists recovery records encrypted under the cloud vault, retains a hashed account tombstone, drains authenticated API requests with a cross-process lock, and coordinates the supported schedule and consent workers. The persistent workflow worker polls the Edge worker, reconciles local job status, and runs the 30-day completed-job metadata purge; the API and worker containers must share the same durable volume and encryption key. The public Edge endpoint cannot accept a client assertion of local cleanup; the API worker-secret route records that acknowledgement only after local cleanup. An admin can resolve a local review only after explicit confirmation and the same ownership checks pass again; this does not bypass review blockers. These code paths have unit tests but have not passed a full hosted end-to-end test. Shared data, ambiguous ownership, Storage, unsupported MFA, or corrupt recovery state can still require support review. Desktop acknowledgements remain separate and are not proof of cleanup on other devices or nonparticipating clients.
- For an operator-approved local review, use `POST /admin/account-deletion/{job_id}/resolve-local-review` with an administrator bearer token and exactly `{"confirmation":"REVIEWED LOCAL OWNERSHIP"}`. The endpoint audits the attempt, reruns both local ownership checks, and leaves the job blocked if either check fails. It cannot resolve remote shared-data/Storage blockers or missing/corrupt recovery state.
- In an isolated instrumented packaged UI with mocked authentication and synthetic files, Source profiling and Join suggestions and preview worked. After those workflows created unattributed browser data, the deletion form reported `browser_review_required` and paused before further local cleanup; synthetic uploads, including another user's upload, remained present. Packaged UI cleanup and recovery were not exercised through completion, and Join export was not tested. The UI also displayed upload metadata files as selectable uploads; that observation has not been investigated.
- A subsequent isolated packaged UI test with account-scoped browser storage produced a Source profile and a two-row Join preview, but deletion paused at `local_review_required` because desktop inspection records had no owner. No local cleanup was performed in that test.
- In a fresh isolated packaged UI with mocked Auth and cloud, Source and Joins worked and five new inspections were attributed to the synthetic owner. An intentionally interrupted deletion removed the target's local uploads and inspections, retained the other synthetic user's upload, and left the pending marker. On restart, the marker blocked `/me`, preventing the UI from reaching the deletion retry. After rebuilding with a fix permitting `GET /me` and its CORS preflight while verifying the pinned test identity and pending owner, the retry reported local cleanup completed; the mock cloud reported completion, the desktop pending marker cleared, and the other user's upload remained. The browser pending warning disappeared, but the individual WebView storage entries were not independently inspected. This is not a Supabase end-to-end test.
- The legacy atomic operation locks Storage metadata only while its transaction runs, not during earlier desktop cleanup or afterward. It cannot prove there are no in-flight object bytes, old signed uploads, or later privileged writes; it is not used by the current Auth Admin worker. Supabase permissions, Auth cascades, Storage behavior and rollback need hosted-project verification before enabling deletion.
- On 2026-11-12, checks on disposable project `zthtkoekvxplppxanwiu` found no bucket or object metadata and confirmed that `postgres` can read and acquire the required Storage table locks and has Auth-user DELETE privilege. A brief `NOWAIT` lock transaction succeeded and was rolled back. Migrations `0001`–`0008` were applied there in one transaction using explicit-project SQL, then recorded in migration history using the CLI and verified against the exact migration files. The installed deletion functions are owned by `postgres`; the atomic function is not executable by `anon`, `authenticated`, or `service_role`, and rejected a nonexistent job lease. A hosted transaction temporarily granted atomic execution to `service_role`, created synthetic Auth users, deleted one through the queue and atomic operation as `service_role`, verified preservation of the other, and rolled back the data and grant. This was not an Edge Function or PostgREST end-to-end test. Other deletion helper functions are executable by `service_role`, including legacy helpers; protect that key and do not expose those functions. No existing account was deleted. These observations can change as the project changes.
- The packaged desktop's isolated test-deletion path is activated only for its pinned disposable Supabase project and when `VITE_FALCONBROOM_TEST_ACCOUNT_DELETION=1` is set at frontend build time. This does not enable the browser deletion UI, API or Edge worker; leave it unset in normal builds.
- In the opt-in test build, newly saved workflow history, drafts, and checkpoints use the authenticated test account's ID instead of the legacy global keys. Legacy global data is not automatically attributed or deleted and still requires review. After confirmed local cleanup, account-scoped browser data is removed; a persistent browser marker retries interrupted cleanup, and a per-account tombstone prevents another participating window from recreating it. Switching accounts without restarting pauses the test UI. These safeguards apply only to participating windows sharing the same WebView storage; they do not prove cleanup of other profiles or devices.
- In the opt-in desktop test path, new upload ownership and inspection attribution use the account returned by the pinned test project's Auth user endpoint. An inspection is attributed only when its input has matching owner metadata; a signed-out or unmatched inspection remains unowned. Existing inspection records are not relabeled, and unowned records still block deletion. Existing source metadata is not independently reverified by this change; legacy or otherwise untrusted metadata requires review.
- With the desktop test-deletion flag enabled, join exports are serialized with other desktop requests and are attributed only when the authenticated user owns both input files. Unknown or mixed ownership remains review-only; overwriting an existing output with unverified ownership is rejected. Join history with missing or mismatched source ownership also pauses deletion. Normal builds retain their existing join behavior.
- The disposable Edge Function was deployed with gateway JWT verification disabled so eventual recovery can work after account removal. Its preflight still verifies the bearer token and password, the enabled job routes verify credentials for mutations and a recovery capability for status, and the worker requires its separate secret. The test-only flag and worker secret are currently absent; unauthenticated preflight returned HTTP 401 and the disabled worker returned HTTP 503.
- Supabase `pg_net` temporarily stores decrypted request headers in its request queue. The disposable project's queue is owned by `supabase_admin` and grants all table privileges to `PUBLIC`; both `anon` and `authenticated` have database privileges to read and modify it. A rolled-back attempt by `postgres` to revoke those grants left their access intact. The replacement scheduler avoids this queue entirely: a `pg_cron` job invokes the existing database claim and atomic deletion functions directly, with no worker secret or HTTP request. This removes the scheduler's dependency on `pg_net` confidentiality and integrity; it does not change or secure `pg_net` for other uses.
- Scheduler installation and each invocation reject API-role writes to the cron job or deletion queue, membership in `postgres`, API-role execution of the claim or retry functions, or API/service-role execution of the atomic function. Other database roles, owners, schema privileges, and changes by trusted administrators still require review. Installation requires an explicit session confirmation and the `postgres` role; the confirmation is not proof of the connected project's identity. Verify the target independently. Never install this test scheduler on production. It bypasses the Edge worker and runs as the scheduling database role, so it does not require the atomic operation to be granted to `service_role`.
- `pg_cron` and `pg_net` were installed in the disposable project. A temporary harmless cron job ran successfully and was removed; a separate synthetic `pg_net` request reached the disabled worker and received HTTP 503. The secret-free replacement scheduler was installed and its command executed inside rolled-back hosted transactions with the deletion queue locked and initially empty. The idle command ran as `postgres`; another test created two synthetic Auth rows and a ready job, deleted the target, preserved the other user, and rolled back. No schedule or job persisted. An actual scheduled execution and persistent hosted deletion remain unverified. No deletion schedule or worker secret is installed.
- Neither a clean inventory nor the managed write lease prevents an administrator, privileged integration, or signed upload from creating data outside the supported endpoint. Keep production deletion disabled. Do not enable the destructive path until the selected Storage mode, exact migration set, write fencing, recovery and Auth-last behavior are verified end to end in a disposable hosted project.
- Run end-to-end tests in the disposable test project before any production deployment. Apply migrations `0009`, `0010` and `0011` as new migrations when applicable; never edit or re-run migrations `0001`–`0008`. The API/worker feature flags must remain off until hosted verification is complete.
- The existing non-desktop backend needs `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY`; keep the service-role key server-side and never bundle it in the desktop app.
- Local output files referenced by account-owned history must have matching owner metadata before deletion can remove them. If legacy output ownership cannot be verified, account deletion reports a failure and retains the history record for investigation and retry; do not assign ownership based only on a filename.
- Review policies carefully and adapt the role semantics to your product (e.g. add `owner`, `admin`, `member` roles).
- For production, consider adding audit tables and more restrictive policies (and testing with a non-privileged `anon` role).
