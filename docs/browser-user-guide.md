# Using FalconBroom in Chrome

This guide covers the browser app at `https://falconbroom.com/app`. It is
separate from the installed Windows desktop app. The browser build sends
selected files to the FalconBroom account service; it is not an offline or
local-only mode. The service processes account data on its server. Use
synthetic or non-sensitive data during beta evaluation, keep original files
and backups, and verify results.

## Upload files and create schedules

1. Sign in at `https://falconbroom.com/app`.
2. In automatic workflow schedule settings, use **Upload files** to select
   supported CSV, TSV or XLSX files, or **Upload a folder's files** to select
   supported files from a folder. The browser uploads each file separately to
   your account vault. Folder hierarchy is not retained. Unsupported file
   types are skipped.
3. Use the uploaded vault copies when configuring workflow inputs and
   schedules. A browser schedule does not watch the original files on your
   computer and will not automatically refresh when those originals change.
   Upload a new copy to use changed contents.
4. For a CSV or TSV larger than the standard input limit, choose **Large
   CSV/TSV mode** when creating the schedule and upload the file using the
   large-input control. Unlike standard uploads, large-mode inputs and outputs
   have no fixed byte-size ceiling: the API calculates capacity from currently
   available memory, commit and vault storage. The available capacity can
   change between upload and execution, and an upload or run can be rejected
   if resources are insufficient. This mode accepts one CSV/TSV input only;
   it does not support joins, branches, quality rules or most transformations.
   It remains limited to 100,000 rows, 200 columns and 1,000,000 cells, with
   CSV headers limited to 1 MiB and a time-limited worker.
5. For local SQLite tables, install and pair the Windows helper, register the
   database, select a table and upload a sample snapshot. The database itself
   stays on your computer; the selected table snapshot is uploaded to your
   account vault. A scheduled helper input monitors that database and uploads
   a fresh table snapshot after it changes and remains stable. See
   [local-folder-helper.md](local-folder-helper.md) for limits and security
   details.
6. For unattended monitoring of changing local folders, optionally install
   and pair the separate Windows helper, then choose its registered folders
   as schedule inputs. See [local-folder-helper.md](local-folder-helper.md)
   for installation, scope and security details.

## Download outputs

- **Download** saves a regular file through the browser's normal download
  handling.
- **Save as…** opens Chrome's file picker when supported, allowing you to
  choose the destination. This saves an ordinary decrypted copy outside the
  account vault. If Chrome does not support the picker, use **Download**.
- **Download encrypted ZIP** creates a passphrase-protected archive for an
  eligible account-owned output. Use a passphrase of at least 20 characters,
  keep it separately, and do not lose it: FalconBroom cannot recover it.
  Archive filenames and sizes remain visible. Extracted files are not
  protected by the ZIP.

Downloads are local copies and are not removed when you delete an upload,
sign out, or remove a schedule. Review files before sharing them; spreadsheet
software may interpret some CSV values as formulas.

## Browser notifications

In schedule settings, choose **Turn on browser notifications** and grant
Chrome's permission if prompted. Notifications are generic and do not include
workflow names, paths or row values. They are checked only while FalconBroom
is open in a signed-in browser page. They do not use Web Push and will not
arrive while Chrome is closed. You can turn them off in FalconBroom or change
the site's notification permission in Chrome settings.

## Data and privacy

Uploads, workflow definitions, settings, checkpoints, schedules, run history,
queued helper snapshots and outputs are associated with your signed-in account
and stored by the cloud service. The service encrypts managed data at rest,
but this is not end-to-end encryption: the API and worker process authorized
data on the server. Large CSV/TSV files and helper-created SQLite table
snapshots are uploaded and processed by the cloud service. Large input/output
byte capacity is determined by current server resources, not a fixed 100/20
MiB ceiling. An ordinary
download or **Save as…** copy is outside the vault. Deleting a source upload
does not necessarily remove related workflow snapshots, outputs, history or
copies saved elsewhere.

Read the [draft customer privacy notice](customer-privacy-notice-draft.md) and
[browser deployment notes](browser-mvp-deployment.md) for data-handling,
service and operational limitations. The privacy notice is still a draft, and
the production configuration must be independently verified before real users
rely on it.
