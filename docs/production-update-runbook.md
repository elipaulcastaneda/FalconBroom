# FalconBroom Production Update Runbook

**Last updated:** 2026-12-31
**PDF companion:** [production-update-runbook.pdf](./production-update-runbook.pdf)

This runbook describes how to release changes to FalconBroom's browser app and
API. A Git push does not update every part of production: Vercel may deploy the
browser build automatically when its Git integration is configured, while the
API on the DigitalOcean Droplet is built and replaced separately.
If the optional Windows local-folder helper itself changes, publish and
distribute its separate release artifact as described in
[`local-folder-helper.md`](./local-folder-helper.md); updating the browser, API
or worker does not update helper executables already installed on users'
computers.

## Current deployment baseline

Verified on 2026-12-30:

- The API runs in Docker on the DigitalOcean Droplet, bound to
  `127.0.0.1:8080` and proxied through Caddy over HTTPS.
- DigitalOcean Block Storage is mounted at `/mnt/falconbroom_api_data` on the
  Droplet and bind-mounted at `/app/data` in the API container.
- The running API container is `falconbroom-api`; its restart policy is
  `unless-stopped`.
- The production environment copied from the running container is stored in
  `/root/falconbroom-api.env`. It must remain private and root-readable only.
- The cloud-vault marker is present, and the first cloud-vault startup
  encrypted 195 existing server-side data files.
- The old container `falconbroom-api-pre-cloud` predates cloud-vault support.
  **Do not start it against the current data volume.**

The API uses file-backed storage. Keep one API instance attached to this
volume. Do not deploy this version to DigitalOcean App Platform: it cannot
mount the volume required by this API.

Persistent user data remains on the mounted Block Storage volume, not in the
replaceable Docker image. A code deployment preserves it only when the same
volume remains mounted at `/app/data` and the exact `DATA_ENC_KEY` remains
available. Account-workflow revisions reject stale writes, but they are not a
backup and cannot protect against deleting/replacing the volume, losing the
key, or an unsafe migration. Take snapshots before data-format changes and
never use Docker volume/image cleanup as part of a release.

## What a Git push updates

- **Browser app at `/app`:** Vercel can build it from this repository if the
  browser-app Vercel project is connected to the correct GitHub repository
  and production branch. Verify this in Vercel; this runbook cannot infer the
  dashboard's current Git settings.
- **FalconBroom API:** not updated by the Git push. Pull the intended commit
  on the Droplet, build a uniquely tagged Docker image, and replace the API
  container.
- **Main website and `/app` rewrite:** usually a separate Vercel project.
  Update that project only when its website code or rewrite configuration
  changes.
- **Supabase Auth and database:** not changed by ordinary application
  deployment. Dashboard settings are manual; schema migrations use the
  separate manual GitHub Actions workflow described below.
- **Droplet volume and encryption key:** not replaced by a code deployment.
  Keep the volume mounted and preserve the exact `DATA_ENC_KEY`.
- **Optional Windows local-folder helper:** a separate executable distributed
  through the GitHub Release workflow. It is not updated by Vercel or Docker
  deployment. Rebuild/release and reinstall it on each computer only when
  helper code changes; ordinary browser/API changes do not automatically
  require a helper update.

For changes requiring both frontend and backend, keep API changes backward
compatible where possible. Deploy the API first when it remains compatible
with the currently deployed frontend; deploy the frontend after the API is
healthy. For a breaking API change, coordinate a maintenance window and
deploy both as a planned release.

## Before each release

1. Review the change and identify whether it affects API behavior, database
   schema, file formats, encryption, environment variables, or storage.
2. Wait for the relevant GitHub Actions checks to pass. The repository CI
   workflow runs backend tests on Python 3.11 and 3.12. The Windows sidecar
   check is separate. Run the frontend tests and browser build locally when
   frontend code changes:

   ```bash
   node --test frontend/tests/*.test.mjs
   npm --prefix frontend run build:web
   ```

3. For a data-format, encryption, or storage migration, take a DigitalOcean
   volume snapshot before starting the new API. In the control panel, open
   **Volumes**, select `falconbroom-api-data`, open **…**, then choose
   **Take Snapshot**. Prefer a maintenance window with the API stopped for a
   consistent snapshot. Wait for the snapshot to complete.
4. Confirm the storage mount is active before deployment:

   ```bash
   findmnt /mnt/falconbroom_api_data
   docker inspect falconbroom-api --format '{{range .Mounts}}{{println .Source "->" .Destination "rw=" .RW}}{{end}}'
   ```

5. Keep secrets out of terminal transcripts, Git, Vercel frontend variables,
   and this runbook. Do not print `/root/falconbroom-api.env` or any
   `DATA_ENC_KEY` value.

## Browser frontend release on Vercel

### Verify the project settings once

In the Vercel dashboard:

1. Open the project that builds the browser app.
2. Open **Settings → Git**. Confirm the connected repository is
   `elipaulcastaneda/FalconBroom` and note the **Production Branch**.
3. Open **Settings → General** and confirm the project root is `frontend`.
   The checked-in `frontend/vercel.json` supplies the browser build command
   and SPA rewrites.
4. Under **Settings → Environment Variables**, confirm the production values
   for `VITE_API_URL`, `VITE_SUPABASE_URL`, and
   `VITE_SUPABASE_ANON_KEY`. The API URL must be the HTTPS API hostname served
   by the Droplet. The Supabase browser key is the publishable/anon key, never
   the service-role key.

Changing a Vercel environment variable requires a new deployment to take
effect. Keep the Vercel project connected to the repository so pushes to the
configured production branch create a production deployment. Other branches
normally create preview deployments; review a preview before merging when
practical.

### Deploy and verify

1. Push or merge the reviewed commit to the Vercel project's production
   branch.
2. In Vercel, open the browser-app project and select **Deployments**. Confirm
   the deployment for the intended commit finishes successfully.
3. If no deployment starts, check **Settings → Git** and the project's
   deployment settings. If Git deployment is intentionally disabled, use
   **Deployments → Redeploy** on the correct commit.
4. Open `https://falconbroom.com/app`, hard-refresh with **Ctrl+Shift+R**, and
   check sign-in and the affected feature.
5. For workflow changes, open **Workflows** and confirm the
   `account-workflow` requests for checkpoints, drafts, and history succeed.

The main website's Vercel project is separate from the browser-app project.
Its `/app` rewrite usually needs no change for an ordinary browser-app code
release. If the rewrite or main-site code changes, deploy and verify that
website project separately.

## API release on the DigitalOcean Droplet

Run Git as the repository owner (`fbuser`), not as `root`; the checkout at
`/srv/falconbroom` is owned by `fbuser`. Use `root`/`sudo` for Docker
operations. Do not use `git config --global safe.directory` to bypass the
ownership check.

### 1. Update the checkout

SSH to the Droplet. Check the branch and worktree before pulling:

```bash
sudo -u fbuser -H git -C /srv/falconbroom status --short
sudo -u fbuser -H git -C /srv/falconbroom branch --show-current
sudo -u fbuser -H git -C /srv/falconbroom log -1 --format='%h %cs %s'
```

If the worktree is dirty, stop and review those changes; do not overwrite
them. Confirm the branch is the intended deployment branch, then update it:

```bash
sudo -u fbuser -H git -C /srv/falconbroom pull --ff-only
sudo -u fbuser -H git -C /srv/falconbroom rev-parse --short HEAD
```

If the pull fails, the branch is unexpected, or the intended code is absent,
stop and resolve that before building.

### 2. Build and verify a uniquely tagged image

Use the commit hash as the image tag so the release is traceable and does not
overwrite `latest`:

```bash
COMMIT=$(sudo -u fbuser -H git -C /srv/falconbroom rev-parse --short HEAD)
IMAGE="falconbroom-api:$COMMIT"
sudo docker build -t "$IMAGE" /srv/falconbroom
```

Check that the image imports the API:

```bash
sudo docker run --rm --entrypoint python "$IMAGE" -c 'import fbroom.main'
```

For a change with an important expected source marker, verify that exact
marker in the image too. For example, the initial cloud-vault release was
checked with:

```bash
sudo docker run --rm --entrypoint grep "$IMAGE" \
  -n initialize_cloud /app/fbroom/main.py
```

The grep command is specific to releases expected to contain that code; it
is not a universal test for later commits.

### 3. Preserve runtime configuration

The production environment file is `/root/falconbroom-api.env`; it was
captured from the working container and is root-only. Confirm it exists and
is private without printing its contents:

```bash
sudo test -s /root/falconbroom-api.env
sudo stat -c 'mode=%a owner=%U:%G file=%n' /root/falconbroom-api.env
sudo grep -q '^DATA_ENC_KEY=.' /root/falconbroom-api.env && echo 'DATA_ENC_KEY is present'
```

If production environment values are intentionally changed, update the
protected environment file through the approved secret-handling process and
keep its mode `600`. Never put production secrets in a Vercel `VITE_`
variable.

Confirm the current container still uses the expected port and volume before
replacing it:

```bash
docker inspect falconbroom-api --format 'network={{.HostConfig.NetworkMode}} user={{.Config.User}} ports={{json .HostConfig.PortBindings}} restart={{.HostConfig.RestartPolicy.Name}}'
docker inspect falconbroom-api --format '{{range .Mounts}}{{println .Source "->" .Destination "rw=" .RW}}{{end}}'
```

The verified deployment uses the `bridge` network, the default container
user, `127.0.0.1:8080 -> 8080/tcp`, restart policy `unless-stopped`, and
`/mnt/falconbroom_api_data -> /app/data` read/write. Preserve any intentional
changes if the live settings differ.

### 4. Stop the worker before replacing the API

When the persistent workflow worker is deployed, stop it before replacing
the API so an older worker cannot process schedules while a new API image is
running startup migrations. Keep the stopped container for rollback:

```bash
sudo docker stop falconbroom-worker
sudo docker rename falconbroom-worker "falconbroom-worker-prev-$COMMIT"
```

Skip these commands when no worker container has been deployed yet.

### 5. Replace the API container

For a release that changes persistent data or encryption, take and verify a
volume snapshot before starting the new image. For a normal code-only release,
follow the established backup schedule and assess whether a fresh snapshot is
warranted.

Choose an unused name for the stopped previous container. The commands below
use the commit hash; if that name already exists, choose another unique name.
Then replace the running container:

```bash
PREVIOUS="falconbroom-api-prev-$COMMIT"
sudo docker stop falconbroom-api
sudo docker rename falconbroom-api "$PREVIOUS"

sudo docker run -d \
  --name falconbroom-api \
  --restart unless-stopped \
  --env-file /root/falconbroom-api.env \
  -p 127.0.0.1:8080:8080 \
  -v /mnt/falconbroom_api_data:/app/data \
  "$IMAGE"
```

This brief stop/start causes API downtime. Do not run two API containers
against the same file-backed data volume.

### 6. Verify the new API and start the worker

Check that the container is running, review startup logs, and verify the
volume and cloud-vault marker:

```bash
docker ps --filter name=falconbroom-api
docker logs --tail 150 falconbroom-api
docker inspect falconbroom-api --format '{{range .Mounts}}{{println .Source "->" .Destination "rw=" .RW}}{{end}}'
docker exec falconbroom-api sh -lc 'test -f /app/data/.vault/cloud-vault-v1 && echo cloud-vault-marker=present || echo cloud-vault-marker=absent'
docker exec falconbroom-api sh -lc 'test -f /app/data/.vault/cloud-data-migration-v1 && echo cloud-data-migration=complete || echo cloud-data-migration=incomplete'
curl -fsS https://<your-api-host>/ready
```

The production API requires HTTPS, so a direct request to
`http://127.0.0.1:8080/ready` returns HTTP 400 (`HTTPS required`) even when
startup completed successfully. Check readiness through the public HTTPS API
hostname; expect `{"ready":true}`. Keep each marker command on one shell line
so its `echo` text is not split into a second command.

Check the public HTTPS health endpoint as well:

```bash
curl -i https://<your-api-host>/health
```

Expect HTTP 200. For browser changes, hard-refresh
`https://falconbroom.com/app`, sign in, and test the changed feature. In
Chrome, use **F12 → Network** to inspect failing `account-workflow` requests.
Use synthetic data to smoke-test uploads and account isolation; verify one
test account cannot access another's files.

If startup reports a vault key, migration, or data error, stop and investigate.
Do not change `DATA_ENC_KEY`, delete the marker, or repeatedly restart.

The persistent worker runs the same image and volume, has no published port,
and needs the vault key but not the API's Supabase/JWT credentials. For the
current production setup, create a root-only worker environment file containing
only the existing, nonempty `DATA_ENC_KEY` without printing it:

```bash
sudo sh -c 'set -e; umask 077; grep "^DATA_ENC_KEY=." /root/falconbroom-api.env > /root/falconbroom-worker.env'
sudo chmod 600 /root/falconbroom-worker.env
sudo grep -q '^DATA_ENC_KEY=.' /root/falconbroom-worker.env && echo 'worker vault key is present'
```

Keep the copy command on one line. If it reports an error, do not start the
worker; the final check only proves that the file contains a nonempty value,
not that a failed copy used the current API key.

Start the worker only after `/ready` reports `{"ready":true}` and the cloud
migration marker is present. Use the same image tag as the API:

```bash
sudo docker run -d \
  --name falconbroom-worker \
  --restart unless-stopped \
  --env-file /root/falconbroom-worker.env \
  -e ENV=production \
  -e FALCONBROOM_LOCAL_MODE=0 \
  -e FALCONBROOM_SCHEDULE_WORKER_POLL_SECONDS=15 \
  -v /mnt/falconbroom_api_data:/app/data \
  --entrypoint python \
  "$IMAGE" -m fbroom.workflow_worker
```

Verify it has no published ports and is polling:

```bash
sudo docker ps --filter name=falconbroom-worker
sudo docker logs --tail 100 falconbroom-worker
sudo docker inspect falconbroom-worker --format '{{range .Mounts}}{{println .Source "->" .Destination "rw=" .RW}}{{end}}'
```

On later releases, repeat the worker environment-file check if needed, then
start the worker from the exact same new image tag as the API. The API and
worker share a Linux file lock for schedule checks; the browser treats that
specific contention response as a benign skipped poll. Do not run old and new
worker images concurrently. Monitor memory on this 1 GB Droplet; the worker
uses a conservative 15-second poll by default, but actual schedule execution
can be resource-intensive.

## Optional local-folder helper release

The helper is a Windows executable, not a container. When helper source code
changes, run the repository's **Release** GitHub Actions workflow. A tagged
`v*` release publishes the Windows installer and helper assets as a prerelease;
a manual workflow run provides an Actions artifact. Download the helper
executable, installer script and checksum from the same run/release, verify the
SHA-256 checksum, then follow
[`local-folder-helper.md`](./local-folder-helper.md) to install or update it
on each Windows computer. Rerunning the installer replaces the executable
while preserving its separate settings and pairing. No server environment
variable or Supabase schema change is needed for these browser/helper features.

## Rollback and cleanup

- Keep the previous container stopped until the new release passes checks.
- Keep the previous worker stopped as well. If rollback is needed, use an API
  and worker image pair known to support the current on-volume data format.
- The stopped `falconbroom-api-pre-cloud` container is a legacy image and must
  not be started against the migrated cloud-vault data.
- For a later release, rollback to a prior image only if that image supports
  the current on-volume data format. If a migration changed stored data,
  restore the matching volume snapshot using a deliberate recovery procedure;
  simply starting an old container is not a safe rollback.
- Do not remove the snapshot or prior compatible image until the release has
  been stable and the recovery plan is clear. Avoid broad image-prune or
  volume-delete commands during deployment.

## Supabase schema migrations

Ordinary code releases do not require Supabase dashboard changes. When a
reviewed database migration is intentionally ready, the repository's
`Supabase migrations` GitHub Actions workflow is manually dispatched:

1. In GitHub, open the repository's **Actions** tab.
2. Select **Supabase migrations**.
3. Choose **Run workflow** only after reviewing the pending migration and
   confirming the configured repository secrets target the intended Supabase
   project.
4. Review the workflow result and verify the affected application behavior.

That workflow runs `supabase db push --confirm` using
`SUPABASE_ACCESS_TOKEN` and `SUPABASE_DB_URL` stored as GitHub secrets. Do not
put those credentials in this document, a browser build, or a command that
prints them. Supabase Auth redirect URLs and other dashboard settings remain
manual and should only be changed when the feature requires it.
