# Browser and local-helper testing

Use a dedicated Supabase test project/account and synthetic files. Do not run
restore, schedule, delivery or deletion tests against a production account.
For account-deletion tests, use the dedicated
[pre-production release test plan](account-deletion-release-test-plan.md);
it covers managed Storage, TOTP/WebAuthn step-up, helper cleanup and expiry,
provider-neutral billing gates, restart recovery and retention. The billing
cases exercise only the database contract; a processor adapter must be
implemented and verified after a provider is selected.
The browser app uses the authenticated cloud API; automatic schedules also
require the persistent worker. The optional local-folder helper is a separate
Windows executable and must be paired with the test account. See the
[browser deployment guide](browser-mvp-deployment.md) and
[helper guide](local-folder-helper.md) for deployment and installation details.
The desktop-specific workflow walkthrough remains in
[Testing Workflows](workflow-testing.md).

## Automated checks

From the repository root, run the account backup, helper and scheduled-workflow
tests:

```powershell
python -m pytest tests/test_account_backup.py tests/test_local_folder_helper.py tests/test_local_folder_helper_service.py tests/test_reusable_workflows.py -q
```

From `frontend`, run the focused browser download and notification tests and
build the website bundle:

```powershell
node --test tests/browserFileAccess.test.mjs tests/browserNotifications.test.mjs
npm run build:web
```

The Python tests cover account-scoped, encrypted backup export/merge restore;
helper pairing and account isolation; snapshots and schedule queueing; queued
delivery download, checksum verification, acknowledgement and safe handling
of existing files; and automatic-schedule behavior. The Node tests exercise
the browser Save As/Save to folder flows and notification permission/event
behavior. These tests do not prove a deployed Supabase project, Vercel rewrite,
DigitalOcean volume, cloud worker or Windows helper release works end to end.

The focused deletion checks are also available from the repository root:

```powershell
node --test supabase\functions\delete-account\jobs.test.mjs supabase\functions\delete-account\router.test.mjs supabase\functions\delete-account\worker.test.mjs supabase\functions\account-storage\write.test.mjs frontend\tests\accountDeletionMfa.test.mjs
python -m pytest tests\test_account_deletion_gate.py tests\test_account_deletion.py tests\test_local_folder_helper.py tests\test_local_folder_helper_service.py tests\test_supabase_deletion_migration.py -q
```

The PostgreSQL-backed migration checks require a separately configured,
disposable local database. Passing unit tests do not substitute for the hosted
release matrix.

## Browser workflow and download checks

1. Sign in to the test deployment. Upload synthetic CSV, TSV, flat JSON,
   Parquet or XLSX inputs and confirm the expected workflow can review and run
   them. Folder uploads are individual files; do not expect folder hierarchy
   to be retained.
2. For a large CSV/TSV, explicitly enable large-input mode. Confirm the UI
   restricts the workflow to one supported input and the documented limited
   operations. Available byte capacity depends on current API resources and
   can change between upload and run; a rejection for insufficient capacity is
   possible.
3. Try ordinary download, Chrome **Save as…**, and **Save to folder…** with a
   synthetic output. The browser file pickers require user interaction and
   supported browser APIs. Confirm a same-name destination is not overwritten.
   If a write is interrupted, inspect the selected folder before retrying.
4. Export an encrypted account backup, then restore it to the same test
   account. Confirm missing files are restored and existing files are skipped,
   not replaced. Try an incorrect passphrase, a damaged archive and a backup
   under a different account; each should be rejected. Pair the helper again
   after restoring because pairing credentials are not part of the backup.
   Keep the downloaded backup and its passphrase separate.

## Local input and scheduled delivery checks

1. Install the current helper build on a non-production Windows profile,
   pair it with the test account, and register a synthetic folder. Create a
   schedule and confirm that a stable supported file change produces a new
   cloud snapshot and run. The helper does not scan subfolders.
2. Register multiple exact files using **Choose a local file…** and use them
   as a schedule's inputs. Confirm that all are registered with the same
   helper. Try CSV, TSV, JSON, Parquet and XLSX inputs supported by the test
   workflow; remove one registered file and verify its dependent schedule
   pauses for review.
3. Register a synthetic SQLite database and select a table. Verify that the
   helper reads it read-only and uploads a CSV table snapshot after a stable
   change. Confirm that SQLite inputs are not mixed with monitored folder
   inputs in one helper schedule. The database remains local; the selected
   snapshot is uploaded.
4. Register a local delivery folder and select it in a schedule. Test both
   plaintext and encrypted ZIP delivery with synthetic output. Verify the
   helper retrieves a queued output, checks its SHA-256 digest and acknowledges
   it only after publication. An identical existing file may be acknowledged
   as an already completed delivery; a different same-name file must remain
   unchanged and the delivery must report an error.
5. For encrypted scheduled browser delivery, explicitly test the opt-in to
   remember its passphrase. It is encrypted at rest in the account workspace
   so the worker can create the archive while the browser is closed, but the
   service can access it during processing. Account backups include
   account-owned schedule records, including a remembered delivery passphrase,
   protected by the backup passphrase. Do not use a real user's archive or
   passphrase for this test.
6. Configure browser notifications on a schedule, grant Chrome permission, and
   test an eligible schedule attention event while signed in with the page
   open. Confirm notifications are generic and that opting in on one schedule
   does not opt in another. Do not expect notifications while the page is
   closed; this build does not use Web Push.
7. Stop the helper or disconnect the test device during delivery. Confirm the
   schedule reports that delivery is pending or failed and that no different
   existing local file is overwritten. Restart the helper, review the status
   and verify that queued deliveries can be retried safely.

Record the deployed browser, API, worker and helper versions with test results.
Updating the browser deployment does not update the API, worker or installed
helper; follow the [production update runbook](production-update-runbook.md).
