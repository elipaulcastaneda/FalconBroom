# Optional Windows local-folder helper

The helper enables the browser app to monitor selected folders while Chrome is
closed. It runs as the signed-in Windows user, periodically uploads changed
CSV, TSV and XLSX file snapshots to that user's encrypted account vault, and
lets the existing cloud worker process queued snapshots on the schedule's next
run. It is optional and does not change the desktop app.

The helper currently supports Windows only. It scans files directly inside
each selected folder (not subfolders), accepts files up to 20 MiB, and waits
until file size and modification time have remained stable for 60 seconds.
Files in joined input folders are paired by filename stem, without regard to
case. Every input in one helper schedule must come from folders registered on
the same helper. The helper polls every 15 seconds; a detected snapshot is
queued in the cloud, but does not run until the schedule is due and the
persistent workflow worker is available. Changing or deleting the original
file does not alter a snapshot already uploaded.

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

The browser sends the current Supabase access token to the helper only during
explicit pairing. The helper stores its separate device credential in Windows
Credential Manager; its settings file stores the API address, folder paths,
scan state and retry metadata under
`%LOCALAPPDATA%\FalconBroom\LocalFolderHelper`. The API stores only a hash of
the device credential in the encrypted cloud vault. The helper does not
upload unsupported file types or recurse into subfolders. If a folder becomes
unavailable, a file is changing, or input names are ambiguous, check the
helper's status message in the schedule settings and its log at
`%LOCALAPPDATA%\FalconBroom\LocalFolderHelper\helper.log`.

## Manage, revoke and update

- Remove an individual folder from the helper list in the browser settings.
  Schedules that use it are paused for review. Their already-uploaded queue
  items remain in the account vault; inspect or skip those items before
  deciding what to do next. Create a new schedule after choosing a replacement
  folder.
- Use **Revoke pairing** before uninstalling or transferring the computer.
  Revocation invalidates the device credential and pauses schedules using the
  helper. It does not delete uploaded inputs, outputs or history. Review
  queued items separately.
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
