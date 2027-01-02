# Account deletion: pre-production release test plan

**Status: pre-production only.** Run this plan only against a disposable
Supabase project and synthetic accounts. Do not enable account deletion for
real customers until every release gate in this document has passed and the
remaining operational decisions are documented.

This plan covers the opt-in browser API, Supabase Edge Function, persistent
worker, local account cleanup, TOTP/WebAuthn step-up, managed Supabase Storage,
recovery, provider-neutral billing lifecycle gates, and 30-day deletion-job
metadata retention. It does not erase copies outside the covered FalconBroom
API/database paths or promise erasure of offline clients and downloaded copies.

## 1. Prepare an isolated environment

1. Create a **separate Supabase project** for deletion testing. Record and
   independently verify its project reference and URL before applying SQL or
   deploying functions. Use no production credentials or customer data.
2. Create synthetic users:
   - **Account A:** the account to delete; prepare one run without MFA and one
     with a verified TOTP factor.
   - **Account B:** an unrelated account whose data must survive every test.
   - Optionally create **Account C** with a verified phone-only factor to
     verify the unsupported-method refusal.
   - Create **Account D** with a WebAuthn factor only after confirming that the
     disposable Supabase Auth project supports the experimental SDK feature.
3. Choose one Storage mode for the candidate environment:
   - `permanently_disabled`: keep the project bucket/object-free and disable
     integrations that could create Storage data. An empty inventory is a
     point-in-time check, not a write barrier; if privileged or signed-upload
     writers may create data, stop.
   - `managed`: create a **private** bucket named exactly
     `falconbroom-account-data` in the disposable project. Do not grant client
     or signed-upload access. The only supported write path is the opt-in
     `account-storage` Edge Function; test untracked objects and any
     out-of-band writes as fail-closed review conditions.
4. Use a disposable API/worker deployment with its own durable volume. Run one
   API instance and one persistent worker. Mount the same `/app/data` volume
   into both and configure the same stable `DATA_ENC_KEY`. Back up the test
   volume before exercising deletion and verify that you can restore the
   backup and key.
5. Configure the API and Edge Function for the **same test project URL**, the
   same selected Storage mode, and the same random worker secret (32–512
   characters). In managed mode also set
   `FALCONBROOM_ACCOUNT_DELETION_STORAGE_BUCKET=falconbroom-account-data`.
   To exercise managed uploads, deploy `account-storage` with
   `FALCONBROOM_ACCOUNT_STORAGE_ENABLED=1`,
   `FALCONBROOM_ACCOUNT_STORAGE_BUCKET=falconbroom-account-data`, and a
   narrowly scoped `FALCONBROOM_ACCOUNT_STORAGE_ALLOWED_ORIGINS`. Enable
   `FALCONBROOM_ACCOUNT_DELETION_ENABLED=1` only in this test environment.
   Build the test browser app with
   `VITE_FALCONBROOM_ACCOUNT_DELETION_ENABLED=1`. For WebAuthn, set the public
   `VITE_SUPABASE_WEBAUTHN_RP_ID` and
   `VITE_SUPABASE_WEBAUTHN_RP_ORIGINS` to the exact test RP/domain. Never put
   the service-role key or worker secret in a browser build, source control,
   or a customer device.
6. Deploy the Edge Function with the repository's `supabase/config.toml`.
   Keep the deletion worker running and confirm it polls successfully before
   starting jobs.

Deployment details and the required variable names are in
[`browser-mvp-deployment.md`](./browser-mvp-deployment.md).

## 2. Apply migrations and run local checks

1. Check the target project reference and migration history. Apply
   `0009_deletion_recovery_and_auth_last.sql`,
   `0010_deletion_metadata_retention.sql`, and
   `0011_managed_account_storage.sql` and
   `0012_billing_deletion_lifecycle.sql` as new migrations if they are not
   already present. Do not edit or rerun migrations `0001`–`0008`.
2. Confirm the retention RPC
   `public.falconbroom_purge_completed_deletion_jobs()` is executable by
   `service_role` and not by `anon` or `authenticated`. Confirm the other
   deletion RPC privileges and that the worker uses Auth Admin only after
   database cleanup and the final pre-Auth checks.
3. Run the local PostgreSQL migration/integration test against an **empty,
   disposable local database** named `falconbroom_deletion_test`. Set
   `FALCONBROOM_DELETION_TEST_DSN` to that local database and set
   `FALCONBROOM_DELETION_TEST_PSQL` if `psql` is not on `PATH`. From the repo
   root, run:

   ```powershell
   python -m pytest tests\test_supabase_deletion_migration.py -q
   ```

   The DSN must point to localhost and the named disposable database; the
   test refuses other targets and rolls back its schema/data changes. Do not
   point it at a hosted or production database.
4. Run the focused application, Edge, MFA, and frontend checks from the repo
   root:

   ```powershell
   node --test supabase\functions\delete-account\core.test.mjs supabase\functions\delete-account\jobs.test.mjs supabase\functions\delete-account\worker.test.mjs supabase\functions\delete-account\worker-http.test.mjs supabase\functions\delete-account\router.test.mjs supabase\functions\account-storage\write.test.mjs frontend\tests\accountDeletionMfa.test.mjs
   python -m pytest tests\test_account_deletion_gate.py tests\test_account_deletion.py tests\test_local_folder_helper.py tests\test_local_folder_helper_service.py tests\test_workflow_worker.py tests\test_supabase_deletion_migration.py -q
   Set-Location frontend
   npm run build:web
   ```

   Resolve any failures. A skipped PostgreSQL test is not a pass; configure
   the disposable local database and rerun it.

## 3. Verify disabled and misconfigured gates

Use a fresh synthetic account and confirm there is no deletion job, local
cleanup, Auth change, or database mutation in each case:

- With deletion flags unset, the destructive API/Edge paths remain unavailable
  and the normal browser build does not expose the deletion flow.
- With the API enabled but project URL, Storage mode, or worker-secret
  configuration missing or mismatched, deletion fails closed.
- With the Edge Function disabled or given the wrong worker secret, worker
  polling and local-cleanup acknowledgement are rejected.
- The service-role key and worker secret are absent from browser assets and
  browser network requests.

After each negative case, verify Account A can still sign in and its synthetic
data is unchanged.

## 4. Verify an ordinary account deletion and account isolation

1. Give Account A synthetic, unshared data in each applicable storage path:
   an owned upload, output, workflow history/checkpoint, and any other covered
   account record. Give Account B separate synthetic data.
2. Sign in as A in the test browser. Start deletion using A's correct password
   and the exact confirmation `DELETE MY ACCOUNT`.
3. Confirm the API returns a job reference and the UI reports queued or
   completed status; it must not report success before the worker completes.
4. Wait for the persistent worker. Verify:
   - A's covered server-side files and records are removed.
   - The database deletion step and final pre-Auth check complete before the
     Auth user is deleted through Auth Admin.
   - A's old access token no longer authenticates after completion.
   - The job reaches `completed`; local recovery material no longer contains
     the recovery token/hash or A's user/email fields.
   - B can still sign in and access its own data; none of B's data was changed.
   - In `permanently_disabled` mode, no bucket or object appears in Supabase
     Storage. In `managed` mode, only A's registered test object is removed
     through the Storage API before database cleanup; B's object remains.
5. Inspect server logs, Edge logs and browser network logs for credentials,
   TOTP codes, worker secrets, service-role keys, or recovery tokens. None
   should be exposed.

Repeat with a deletion request that races with an API request or supported
worker operation. The write barrier must drain cooperating work before local
cleanup starts; unrelated accounts must remain unaffected.

## 5. Verify MFA step-up

Use accounts with a **verified TOTP factor** and, if supported, a
**WebAuthn credential** in the disposable project.

1. In the browser deletion flow, load MFA options, choose the verified TOTP
   factor and enter its current code, then submit the password and confirmation.
   Verify that the TOTP challenge completes and the deletion starts. Repeat
   using the WebAuthn authenticator prompt and a registered credential.
2. Try an invalid code. No deletion job may be created; no local files,
   database rows, or Auth account may be removed.
3. Obtain an AAL2 session, allow its TOTP authentication timestamp to become
   older than five minutes, then attempt deletion with that session. It must
   be rejected as requiring a recent step-up.
4. Verify that a WebAuthn-only account can complete step-up and a phone-only
   account is refused before a deletion job is created. Confirm the support
   procedure does not ask the user to disable MFA.
5. Verify an account with no verified MFA factor can still use the password
   confirmation flow.

## 6. Verify fail-closed review and operator resolution

### Local ownership review

1. In the disposable environment, create a synthetic local record with
   missing or ambiguous ownership metadata for Account A. Start deletion.
2. Confirm the request pauses with a local review status, preserves the
   recovery record/tombstone, performs no Auth deletion, and does not remove
   data whose ownership cannot be established.
3. Call the admin status endpoint and confirm it reveals job progress but
   never returns A's email, recovery token, or recovery hash.
4. Try `POST /admin/account-deletion/{job_id}/resolve-local-review` without
   the exact body below and confirm it returns HTTP 400 without changing
   data:

   ```json
   {"confirmation":"REVIEWED LOCAL OWNERSHIP"}
   ```

5. With the blocker still present, call it with the exact confirmation.
   Ownership checks must run again and the endpoint must return HTTP 409;
   Auth deletion must remain blocked.
6. Correct the synthetic fixture only after confirming its true ownership
   from test evidence. Do not assign ownership from a filename. Call the
   endpoint again with an administrator bearer token and exact confirmation.
   Verify the attempt is audited, local cleanup completes only after both
   ownership checks pass, and the persistent worker acknowledges and resumes
   the remote job.

### Remote review cases

Create a separate synthetic case for shared database data and verify it stops
before Auth deletion.

For managed Storage, verify all of the following in the disposable project:

- Upload a synthetic object through the `account-storage` Edge Function and
  confirm it is registered under the authenticated user's prefix.
- Begin a deletion while an upload lease is unresolved. It must return
  `storage_writes_pending`, leave local/account data untouched, and require
  review until the lease is resolved.
- Delete an account with registered objects. The worker must remove its
  object(s) through the Storage API and clear registry rows before deleting
  covered database rows and then Auth.
- Add an untracked object or another bucket, then verify deletion pauses for
  `storage_review_required` before database/Auth deletion. Do not use the
  local-review endpoint to bypass this blocker.
- Simulate an upload timeout after bytes may have been stored. The lease must
  remain until an operator verifies that the request is no longer active and
  runs the operator-only lease review procedure.

For `permanently_disabled` mode, use a separate candidate project and confirm
that it has no buckets or objects before enabling deletion. This mode is an
operator declaration, not a runtime barrier against later privileged writes;
if any Storage inventory appears, disable deletion and investigate. Do not
treat deleting test objects afterward as restoring the permanently-unused-
Storage invariant.
The local-review endpoint must not bypass either Storage-mode blocker.
Missing/corrupt encrypted recovery state must also remain blocked for manual
investigation; this endpoint cannot repair it.

## 7. Verify restart and partial-failure recovery

Use only disposable users and inject failures in the test deployment:

- Stop the worker after the API has accepted the request, then restart it with
  the same volume and `DATA_ENC_KEY`. The job must resume without duplicate
  cleanup or deleting B's data.
- Restart the API after local cleanup but before the worker acknowledgement.
  The recovery file and account tombstone must be restored, the user must
  remain fenced, and the worker must eventually continue.
- Interrupt the worker after the database step and before Auth deletion.
  Retry must recheck the job lease, no-Storage/shared-data conditions, and
  account reservation before Auth Admin deletion.
- Simulate an Auth Admin timeout and an already-absent Auth user. The first
  case must retry without claiming success; the second must finalize
  idempotently only after the earlier steps are confirmed.
- Remove or corrupt a copy of the recovery file only in a disposable test.
  The system must pause for review and must not guess or delete additional
  data.
- Restore the test volume backup with its matching key and confirm recovery
  state is readable. Restore with a deliberately wrong key only in a
  disposable copy and confirm deletion remains blocked.

For each case, record the initial state, injected failure, returned job
status, recovery action, and final state of both A and B.

## 8. Verify helper-request and billing retention gates

1. Queue a cleanup request for a synthetic paired helper that is offline.
   Age its `expires_at` past the deadline in the disposable API volume, then
   let the persistent worker poll while account deletion itself is disabled.
   Verify the expired request is removed and an unexpired request remains.
2. For a billing-gate test only, add an enabled synthetic provider row in the
   disposable database. With no account check, deletion must return
   `billing_review_required` without creating a deletion reservation or
   removing local files. Record a recent `clear` check and verify the empty
   account passes; then add an active, `cancel_pending`, or `unknown`
   subscription and verify the gate blocks deletion.
3. Update the synthetic subscription to a terminal state and record a fresh
   authoritative `clear` check. Verify deletion can start; once reserved,
   subscription/check updates must return `deletion_pending`. Verify the
   worker clears terminal billing metadata and passes its final billing check
   before Auth deletion. Verify an expired (older than 15 minutes) clear
   check blocks a new deletion.
4. Remove the synthetic provider row only after the test account/job is
   complete and all test billing rows are gone.

These tests exercise the provider-neutral database contract only. They do
not verify a real processor, cancellation API, webhook signature, checkout
flow, refunds, invoices, tax records, or provider-side retention.

## 9. Verify 30-day retention

Retention is based on the completed job's `updated_at`. The worker calls the
service-role RPC during its polling cycle.

1. Complete a synthetic deletion and verify the Auth user is absent and the
   completed job/reservation rows still exist during the 30-day window.
2. In the disposable project only, age that completed job's `updated_at` to
   more than 30 days in the past. Do not age unrelated jobs.
3. Let the test worker poll. Verify the completed job and its reservation are
   removed only when the Auth user and covered `teams`, `team_members`,
   `uploads`, and `explanations` rows are absent.
4. Verify a recent completed job, unfinished job, job for an existing Auth
   user, and any completed job with covered rows remain.
5. Verify the local hashed anti-recreation tombstone remains; it is separate
   from the Supabase job-row/reservation retention period.

Do not use production SQL to age or purge records as a test.

## 10. Release evidence and remaining gates

Keep a release record containing the test project reference, applied
migration versions, API/Edge/worker versions, environment flag state, test
results, job references, and evidence that unrelated users were preserved.
Redact all tokens, keys, passwords, and TOTP codes.

Passing tests are necessary, but **not sufficient** for production readiness.
Before enabling the feature for customers, also:

- Prove and maintain the selected Storage invariant. In
  `permanently_disabled` mode, the flag is an operator declaration, not a
  barrier against privileged or signed-upload writes. In `managed` mode, all
  writes must use the fixed-bucket Edge endpoint and hosted tests must verify
  leases, object removal, untracked-object review, and recovery. Neither mode
  fences privileged or out-of-band writes.
- Keep the API single-instance and ensure the persistent worker shares its
  durable volume and stable encryption key. Establish tested volume backups,
  key custody, recovery, worker monitoring, and alerts for stalled or
  review-required jobs.
- Decide and disclose how account deletion treats DigitalOcean volume and
  shared infrastructure snapshots, browser/desktop copies, downloaded
  backups/exports, external systems, and other devices. Server account-scoped
  temporary artifacts are removed during local cleanup; best-effort online
  helper requests clear FalconBroom helper state but do not delete local
  source/destination files. Offline clients and copies outside covered
  server-side stores cannot be remotely erased.
- Document support handling for phone-only MFA, shared data,
  ambiguous ownership, and missing/corrupt recovery state. Do not ask users
  to disable MFA as a workaround.
- Review the privacy notice, deletion/retention claims, and any legal
  retention requirements for the 30-day job metadata window and remaining
  tombstones.
- Migration `0012` provides provider-neutral normalized billing state and
  blocks deletion until every enabled provider has a recent authoritative
  account check and no non-terminal subscription. No processor adapter,
  checkout/customer portal, cancellation request, webhook signature
  verification, or payment/financial-record retention implementation exists.
  Before selling subscriptions, implement and test those provider-specific
  behaviors, including idempotent events and required financial-record
  retention, against the selected processor.

Keep all account-deletion feature flags off for production until the hosted
test matrix passes and every operational gate above has an owner and a
documented procedure.
