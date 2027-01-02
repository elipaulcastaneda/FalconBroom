# Optional Windows local-folder helper

The helper enables the browser app to monitor selected folders while Chrome is
closed. It runs as the signed-in Windows user, periodically uploads changed
supported-file snapshots to that user's encrypted account vault, and lets the
existing cloud worker process queued snapshots on the schedule's next run. It
is optional and does not change the desktop app.

The helper currently supports Windows only. It scans supported files directly
inside each selected folder (not subfolders), accepts files up to 20 MiB
normally, and waits until file size and modification time have remained stable
for 60 seconds. Supported folder and exact-file inputs are CSV, TSV, JSON,
Parquet and XLSX. In the schedule's **Large CSV/TSV mode**, it accepts CSV/TSV
files without a fixed byte-size limit and streams them to the API. The API
calculates upload and run capacity from currently available server memory,
commit and storage; capacity can change and the API can reject uploads or
runs. That mode allows one input and the row, column, cell, transformation and
worker-time restrictions described in the browser guide. Files in joined
input folders are paired by filename stem, without regard to case, and cannot
be combined with the large mode. Every input in one helper schedule must come
from folders registered on the same helper. The helper polls every 15 seconds;
a detected snapshot is queued in the cloud, but does not run until the schedule
is due and the persistent workflow worker is available. Changing or deleting
the original file does not alter a snapshot already uploaded.

The helper can also monitor explicitly selected local files without scanning
their containing folders. Exact-file schedules can use multiple inputs, but
every file must be registered with the same helper. Choose **Choose a local
file…**, upload a sample copy to the account vault for schedule review, and
select the registered files as schedule inputs. The helper uploads a new
snapshot after a selected file changes and remains stable; normal and
large-mode size/resource rules still apply. Removing a registered file pauses
its schedules for review.

The helper can also monitor selected tables in local SQLite databases. It
opens the database read-only, supports `.db`, `.sqlite` and `.sqlite3` files
up to 100 MiB (and a write-ahead log up to 100 MiB), and creates a CSV table
snapshot limited to 20 MiB, 100,000 rows and 1,000,000 cells. SQLite tables
cannot be mixed with monitored folders in one helper schedule. The database
stays on the computer, but the selected table snapshot is uploaded to the
account vault for cloud processing.

## Install and pair

1. Deploy the browser, API and persistent worker versions that contain helper
   support. The API and worker must use the same current image, cloud-vault key
   and mounted `/app/data` volume. Keep the worker private; it needs no public
   port.
2. Download `falconbroom-local-helper.exe`,
   `install_local_folder_helper.ps1` and `SHA256SUMS.txt` from the same
   FalconBroom GitHub release or Actions artifact. For a tagged release, the
   helper is published as a prerelease asset. Verify the executable against
   the included SHA-256 file before running it:

   ```powershell
   Get-FileHash .\falconbroom-local-helper.exe -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```

   Compare the displayed hash with the line for `falconbroom-local-helper.exe`.
   The executable is not code-signed by this workflow; do not bypass a
   Windows security warning unless you have verified that you obtained the
   official release and its checksum.
3. Keep the executable and PowerShell script in the same extracted directory.
   In PowerShell, run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_local_folder_helper.ps1
   ```

   The script copies the helper into the current user's LocalAppData Programs
   directory, registers it to start at that user's Windows sign-in, and starts
   it now. No administrator account is required.
4. Sign in to `https://falconbroom.com/app` in Chrome and open the automatic
   workflow schedule settings. Under **Optional local folder helper**, check
   that a one-time pairing code appears and select **Pair this computer**.
   Pairing binds the helper to the currently signed-in Supabase account. The
   short-lived code expires after 10 minutes and five incorrect attempts; if
   it expires, restart the helper or refresh the page to obtain a new code.
5. Choose **Choose a local folder…** for each folder to monitor. Windows
   displays the native folder picker. If Chrome asks whether the website may
   access devices or services on your local network, allow it for
   `falconbroom.com`; the helper only listens on this computer's loopback
   address.
6. Create a browser automatic schedule. Upload a sample input for each helper
   folder, select the corresponding monitored folder for every input, and
   authorize the schedule. All monitored inputs in that schedule must use the
   same paired helper. Confirm the schedule appears in FalconBroom and that a
   synthetic changed file is uploaded and eventually processed before relying
   on real data.
7. To monitor exact files, choose **Choose a local file…**, select each
   intended CSV, TSV, JSON, Parquet or XLSX file in the native picker, and
   upload a sample copy for every file when creating the schedule. All files
   must be registered with the same helper. Verify with a synthetic file
   change first. Removing a registered file pauses schedules that use it.
8. To monitor SQLite, choose **Add a SQLite database…** in the helper
   controls, select the database in the Windows picker, choose a table, and
   upload its sample snapshot. Use that sample when configuring the schedule
   input and select the same helper database and table. The helper waits for
   the database and its journal files to remain stable, then uploads a new
   snapshot when the selected table's data changes. Verify with a synthetic
   database first. Do not include both SQLite tables and monitored folders in
   one helper schedule.
9. For a large local CSV/TSV folder or exact-file input, enable **Large
   CSV/TSV mode** on a one-input schedule. The helper uploads the file to the
   account vault and the cloud worker processes it; large-mode files are not
   processed locally.
10. To deliver scheduled outputs directly to a local folder, register a
    destination using **Choose a delivery folder…**, then select that helper
    folder and the output format when creating the schedule. The helper must
    be running and paired for delivery. It downloads each queued output,
    verifies its SHA-256 checksum, and publishes it without overwriting a
    different existing file. For encrypted ZIP delivery, choose the option to
    remember the passphrase: it is stored encrypted in the account workspace
    so an unattended worker can create the archive while the browser is
    closed. The service can access the passphrase during processing. If you do
    not want it stored there, use another delivery method.
11. Browser notifications are configured separately for each schedule. They
    are checked only while the signed-in page remains open; they do not use
    Web Push and are not delivered while Chrome is closed.

The browser sends the current Supabase access token to the helper only during
explicit pairing. The helper stores its separate device credential in Windows
Credential Manager; its settings file stores the API address, selected folder
and file paths, delivery-folder paths and identities, scan state and retry
metadata under
`%LOCALAPPDATA%\FalconBroom\LocalFolderHelper`. The API stores only a hash of
the device credential in the encrypted cloud vault. The helper does not
upload unsupported file types or recurse into subfolders. If a folder becomes
unavailable, a file is changing, or input names are ambiguous, check the
helper's status message in the schedule settings and its log at
`%LOCALAPPDATA%\FalconBroom\LocalFolderHelper\helper.log`.

## Manage, revoke and update

- Remove an individual folder or file from the helper list in the browser settings.
  Schedules that use it are paused for review. Their already-uploaded queue
  items remain in the account vault; inspect or skip those items before
  deciding what to do next. Create a new schedule after choosing a replacement
  folder.
- Use **Revoke pairing** before uninstalling or transferring the computer.
  Revocation invalidates the device credential and pauses schedules using the
  helper. It does not delete uploaded inputs, outputs or history. Review
  queued items separately.
- If account deletion is initiated while this helper is online, it checks for
  a token-bound cleanup request during polling. On receipt, it clears the
  FalconBroom pairing, stored device credential and helper settings, then
acknowledges the request when possible. Requests expire after 30 days; the
persistent cloud worker also purges expired requests if the helper never
polls, even while account-deletion processing is disabled.
  This best-effort cleanup does not delete source files, delivered outputs or
  other files on the computer.
  Offline helpers may not receive the request; do not treat this as proof of
  remote erasure.
- To uninstall, revoke the pairing in the browser first, then run the script
  with `-Uninstall`:

  ```powershell
  powershell -ExecutionPolicy Bypass -File .\install_local_folder_helper.ps1 -Uninstall
  ```

  Uninstall removes the per-user startup entry and executable. It does not
  erase the helper settings directory or other FalconBroom data. The browser's
  revoke action also removes the helper credential from Windows Credential
  Manager.
- There is no automatic helper updater. For a later FalconBroom release,
  download the executable and script from the same release, verify the
  checksum, and rerun the installer to replace the executable. Pairing and
  monitored-folder settings are stored separately and are preserved.

The loopback API checks the browser origin, the Host header and the connecting
address, and does not expose a public network listener. This protects against
ordinary cross-site browser requests; it is not a security boundary against
malicious software already running as the Windows user or compromise of the
trusted FalconBroom website. The helper is not a Windows service and only
scans while that Windows user is signed in and the computer is awake.

Before production use, verify the helper with synthetic files and a test
account. Confirm account isolation, snapshot contents, schedule timing,
worker operation, folder removal, revocation and recovery after restarting
both the helper and cloud worker.
