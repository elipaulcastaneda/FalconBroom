# Browser MVP deployment

The browser build serves the existing sign-in, Source, Uploads and Joins
experience under `/app`. It uses the same Supabase project as the desktop app.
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

Deploy the root `Dockerfile` as the API service. It runs the FastAPI backend,
uses `/app` as its working directory and listens on the platform-provided
`PORT`. Point `VITE_API_URL` at the service's HTTPS origin (for example,
`https://api.falconbroom.com`) and configure the DNS for that API hostname.

Attach a DigitalOcean persistent volume at **`/app/data`**. The backend stores
uploads, outputs, ownership metadata, recipes, account records and deletion
jobs in its relative `data/` directory. Without that mount, container-local
files can be lost when the service is replaced. Keep the initial deployment to
one API instance: the current file-based storage is not shared across
replicas. Configure and test backups for the volume separately.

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

The browser build deliberately does not enable desktop workflows, Windows
vault recovery, local folder/SQLite scheduling or Windows notifications.