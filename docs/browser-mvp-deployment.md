# Browser MVP deployment

The browser build serves the sign-in, Source, Uploads, Joins and reusable
Workflows experience under `/app`. It uses the same Supabase project as the
desktop app.
The desktop build remains `npm run build`; the browser build is `npm run
build:web` and writes its files to `frontend/dist/app`.

This is a deployment guide, not a claim that FalconBroom has been deployed or
verified against production Vercel, DigitalOcean or Supabase accounts. Use
synthetic data until hosted authentication, storage, account isolation and
deletion have passed the checks below.

## Vercel browser-app project

Create a Vercel project from this repository with `frontend` as its root
directory. The checked-in `frontend/vercel.json` runs `npm run build:web`,
publishes `dist`, and routes `/app` and app subpaths to the SPA entry point.
Set these build environment variables in Vercel:

- `VITE_API_URL=https://<your-api-host>`
- `VITE_SUPABASE_URL=https://<your-project>.supabase.co`
- `VITE_SUPABASE_ANON_KEY=<your-project-publishable-or-anon-key>`

The Vercel project will have its own deployment hostname. In the Vercel
project that currently serves `falconbroom.com`, add external rewrites to that
hostname, preserving the `/app` prefix. Adapt the existing routing
configuration; do not replace unrelated website routes:

```json
{
  "rewrites": [
    {
      "source": "/app",
      "destination": "https://<browser-app-project>.vercel.app/app"
    },
    {
      "source": "/app/:path*",
      "destination": "https://<browser-app-project>.vercel.app/app/:path*"
    }
  ]
}
```

Add the rewrite rules ahead of any broad catch-all rules. Configure the
Supabase Auth redirect allowlist to include
`https://falconbroom.com/app/`; signup confirmation and password recovery
return there. The browser app displays a startup error if its production API
or Supabase configuration is absent. The Supabase publishable/anon key is
used by the browser; never put a service-role key in a `VITE_` variable.

## DigitalOcean API and durable data

The API requires a durable filesystem at `/app/data`. DigitalOcean App
Platform does not support mounting volumes, and its container filesystem is
ephemeral, so it cannot host this file-backed API safely as configured. Run
the root `Dockerfile` on a DigitalOcean Droplet, attach a DigitalOcean Block
Storage volume, and mount it at `/app/data`. The container uses `/app` as its
working directory and listens on `PORT`; configure a reverse proxy and HTTPS
for the API hostname, then point `VITE_API_URL` at that HTTPS origin.

The backend stores uploads, outputs, ownership metadata, recipes, account
records and deletion jobs in its relative `data/` directory. Keep the initial
deployment to one API instance: the current file-based storage and
request-scoped encryption key are not shared across replicas. Configure and
test backups for the volume separately. Do not deploy this version on App
Platform unless the storage implementation is first changed to a durable
service such as private object storage.

Configure these server environment variables using the platform's secret
settings:

- `ENV=production`
- `JWT_SECRET` (stable, random secret; required at production startup)
- `DATA_ENC_KEY` (valid Fernet key; required at production startup)
- `AUDIT_HMAC_KEY` (stable random key; required at production startup)
- `SUPABASE_URL`
- `SUPABASE_ANON_KEY`
- `SUPABASE_SERVICE_ROLE_KEY` (server-side only; required for Supabase account
  deletion and privileged operations)
- `CORS_ALLOW_ORIGINS=https://falconbroom.com`

For Supabase JWTs signed with an asymmetric key, the backend can obtain signing
keys from the project's JWKS endpoint using `SUPABASE_URL`. If the project
uses an HS256 signing secret, set `SUPABASE_JWT_SECRET` server-side as well.
Never include a Supabase service-role key in the frontend build, repository,
or browser.

Do **not** set `FALCONBROOM_DESKTOP_SECRET` or
`FALCONBROOM_LOCAL_MODE` on this web API. The former requires a desktop
session header; the latter selects local-desktop behavior instead of the
remote authenticated account path.

The API's production CORS configuration permits the configured website origin.
Verify that `/health` succeeds over HTTPS and that an authenticated browser
request can reach `/me` before directing users to `/app`.

## Browser workflows and cloud-vault migration

The browser app reuses the desktop reusable-workflow management UI and the
same workflow API for definitions, saved joins, recipes/checkpoints, uploaded
inputs, run history and results. Browser uploads use the authenticated cloud
upload API; workflow records and managed files are encrypted at rest on the
DigitalOcean volume. Supabase remains the identity provider; it is not the
canonical file store.

Before deploying this version, take and verify a backup of `/app/data` and
preserve the exact `DATA_ENC_KEY`. On the first production startup, the API
creates a cloud-vault key marker and encrypts existing plaintext files under
the managed uploads, outputs, recipes, history, inspections and account
workflow directories. Startup fails rather than replacing a key or
overwriting conflicting files. Keep the volume attached and do not run
multiple API instances: the file-backed store, migration and workflow
scheduler are not multi-instance safe. This migration does not copy desktop
data from users' computers into the cloud. Users must explicitly upload or
recreate desktop-local workflows and data they want available in the browser.
After this version is deployed, a desktop installation connected to this
remote API uses the same account-bound workflow API as the browser. A desktop
installation operating against its local backend continues to use its local
DPAPI vault and does not synchronize automatically; changing its backend does
not migrate its existing workflows or files.

The server decrypts data for authorized processing, so this is encryption at
rest, not end-to-end encryption. Keep `DATA_ENC_KEY` stable and restricted to
the API secret settings; losing it makes encrypted data unrecoverable, while
changing it causes startup to fail closed. Key rotation is not implemented.
Plaintext can exist briefly in server memory and request-scoped temporary
storage during processing. Anyone who compromises the running API or has
privileged access to the server can potentially access decrypted data.

Browser schedules use uploaded account-owned inputs. The repository includes
a persistent worker (`python -m fbroom.workflow_worker`) for automatic checks
when it is deployed as a separate private Docker container. It must use the
same image, cloud-vault key, and mounted `/app/data` volume as the API. It has
no public port and waits for the API's cloud data migration marker before
processing schedules. The API and worker share a Linux file lock to prevent
overlapping checks; the browser's periodic check can continue, and treats lock
contention as a skipped poll. Follow
[`production-update-runbook.md`](./production-update-runbook.md) to deploy and
update both containers together. Do not run old and new worker images
concurrently, and stop the worker before an API release that can migrate
Browser users can select CSV, TSV, flat JSON, supported Parquet and supported
XLSX files, including a folder's files, and upload them individually into the
account vault. Folder structure is not retained. Automatic schedules use
those uploaded copies; they do not watch the original local files or refresh
when those files change. Upload updated files to use newer inputs. The opt-in
large CSV/TSV mode accepts one input and
calculates allowable upload and output sizes from current API memory, commit
and vault storage rather than fixed byte ceilings. It rejects unsupported
workflow features and still has row, column, cell and worker-time safeguards.
A small Droplet may have little available capacity or reject a run.
Completed workflow outputs can be downloaded normally,
saved through Chrome's user-initiated Save as picker, or downloaded as a
passphrase-protected AES-256 encrypted ZIP. Encrypted ZIP downloads require a
passphrase of at least 20 characters and are generated only for the
authenticated account's owned output. Browser notifications are opt-in per schedule and generic; they work only
while the signed-in page is open. Web Push and notifications while Chrome is
closed are not configured. See the
[`browser-user-guide.md`](./browser-user-guide.md) for user steps.

For unattended monitoring of changing local folders, browser users may
optionally install the separate Windows helper described in
[`local-folder-helper.md`](./local-folder-helper.md). It snapshots supported
files to the account vault; the cloud worker runs those uploaded snapshots.
The helper can also read selected local SQLite tables in read-only mode and
upload CSV snapshots when those tables change. The database remains on the
user's computer, but snapshot contents are sent to the cloud. It also streams
single-input large CSV/TSV folder schedules to the API, which checks current
cloud memory, commit and storage before accepting and processing them. These
optional helper features do not change the desktop app. The current helper can
also monitor multiple explicitly selected local CSV, TSV, JSON, Parquet or XLSX
files for a schedule; this requires installing a helper release that includes
multi-file exact-file support. Users can register a local output folder for
unattended scheduled delivery. The helper verifies queued downloads and avoids
overwriting existing files. Encrypted ZIP delivery can remember its passphrase
encrypted in the account workspace so the cloud worker can create the archive
while the browser is closed; this means the service can access the passphrase
during processing. Browser notifications use Chrome's Notifications API, are
configured per schedule, and work only while the signed-in page is open; Web
Push and notifications with Chrome closed are not configured.

The browser Settings include passphrase-encrypted account backup export and
merge restore. These endpoints require an API release containing
`/account/vault-backup/export` and `/account/vault-backup/restore`, plus the
matching browser build. The backup is restricted to recognized account-owned
logical vault files and is bound to the same signed-in account on restore. It
does not include `DATA_ENC_KEY`, helper device credentials, desktop-local
data, or Supabase authentication data. It cannot recover a lost server key or
replace the independent DigitalOcean volume backup. The API temporarily
decrypts a restore archive for validation and must have sufficient temporary
storage; restore adds missing files and leaves existing files unchanged.

Replacing an API container does not itself delete account workflow records,
checkpoints, drafts, history, or uploaded files: these are stored under the
mounted volume and protected by the cloud vault. This relies on keeping the
same volume mounted at `/app/data` and preserving the exact `DATA_ENC_KEY`.
Optimistic revisions reject stale checkpoint/draft/history writes, but they
are not a backup and cannot protect against volume replacement, key loss, or
an unsafe migration. Take and verify volume snapshots before data migrations.

## Account isolation, recovery and deletion checks

Remote uploads are associated with the authenticated Supabase user, and file
operations check that ownership before profiling, joining, downloading or
deleting data. Existing tests cover cross-user file access and join inputs in
`tests/test_file_ownership.py`. The Supabase password-reset flow returns to
`/app/`; Supabase must send confirmation and recovery emails for the same
project.

Before enabling real users, use a separate Supabase test project and synthetic
accounts to verify:

1. Account A uploads a synthetic file and can profile, join and download it.
2. Account B cannot list, profile, join with, download or delete A's file.
3. The file remains available to A after restarting/redeploying the API with
   its persistent volume attached.
4. Password reset and signup confirmation return to `/app/` and allow the user
   to finish the flow.
5. Account deletion reauthenticates the user, removes that user's local data,
   Supabase rows, Storage objects and Auth account, and preserves another
   user's data.
6. In the isolated test project, simulate a deletion-step failure and verify
   that the job remains `needs_attention` and an administrator can retry it.

The repository has tests for account-scoped local files, Supabase JWT
verification, and the deletion sequence/retry using mocked Supabase responses.
Those tests do not prove the configured Supabase migrations, Storage policies,
service-role permissions or production volume work end to end. Review
`supabase/README.md` before enabling deletion; it explicitly calls for
isolated hosted-project verification. Do not use production accounts for the
failure/retry test.

The browser cannot recover Windows-profile-bound desktop vault keys or
desktop-local data. SQLite schedules, monitored local inputs, and unattended
scheduled local-folder delivery require the optional Windows helper; it uploads
input snapshots and downloads completed output deliveries through the account
service. Browser notifications are configured per schedule but require the
signed-in page to remain open. Large CSV/TSV schedule processing runs in the
cloud worker. Verify standard and large uploads, SQLite table snapshots,
schedule selections, scheduled output delivery, downloads, encrypted ZIP
ownership and notification behavior with synthetic accounts and data before
enabling production users. Test optional helper installation, pairing, SQLite
and folder registration, snapshot queueing, delivery, removal, revocation and
schedule execution on a non-production Windows account before enabling it for
users. The privacy notice remains a draft; review the [security notes](security.md) and
[customer privacy notice](customer-privacy-notice-draft.md) alongside this
deployment guide. See the [browser testing guide](browser-testing.md) for
automated commands and the manual parity test plan.