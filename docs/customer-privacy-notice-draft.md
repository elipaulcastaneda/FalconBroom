# FalconBroom Privacy Notice (Draft)

Last updated: January 1, 2027

This draft is provided for review and has not been finalized.

This notice describes the FalconBroom Windows desktop application, the browser
app under `falconbroom.com/app`, and the account and backend services they use.
The desktop app normally processes files on your device. The browser app sends
files you choose to the authenticated FalconBroom account service for storage
and processing. The separate marketing pages may have additional hosting,
logging, cookie or analytics practices; see **Remote services and the website**
below.

FalconBroom is in beta. Please use synthetic or non-sensitive data. Do not
upload sensitive information or information about other people or organizations
until you have assessed whether the service is appropriate for it.

## FAQ

### Where are my files processed?

In the standard desktop configuration, the app runs its processing backend on
your device. Uploaded files, generated outputs, recipes, inspection results,
and processing history are stored in the app's local data directory. On
Windows, the installed app uses its operating-system application data
directory. You choose where to save exported or downloaded files.

If your app is configured to use a remote backend, files you upload are sent to
that backend for processing and may be stored on its server. Versions with
remote-service settings require HTTPS for a configured remote backend; older
versions may permit unencrypted HTTP. Check the backend URL and your
organization's configuration before uploading files.

In the browser app, files you select are sent over HTTPS to the FalconBroom
account API and stored in your account's cloud vault on server storage. The
server encrypts managed data at rest, but this is not end-to-end encryption:
authorized server processing decrypts data, and plaintext can exist temporarily
in server memory or temporary processing storage. An uploaded file is a copy;
FalconBroom does not edit or delete the original file on your computer.

The browser can upload supported CSV, TSV, flat JSON, Parquet and XLSX files
selected individually or from a folder. Files are uploaded individually; the
original folder structure is not retained. Browser schedules normally use the
uploaded vault copies and do not monitor or refresh from the original files.
If you separately install and pair the optional Windows local-folder helper,
it can upload changed snapshots from selected folders or multiple explicitly
registered local files for scheduled processing. For SQLite, it reads selected
tables locally and uploads CSV snapshots; it does not upload the database
itself. The helper can also download completed scheduled outputs to a
registered local folder; it must be running on the signed-in Windows computer
for monitoring and delivery.

Large CSV/TSV mode uploads and processes files subject to server-resource-based
byte capacity, plus row, column, cell, workflow and execution-time limits.
Scheduled encrypted ZIP delivery can store its passphrase encrypted at rest in
the account workspace so the worker can run while the browser is closed; the
service can access that passphrase during processing. See the specific
disclosure below.

### What information does FalconBroom collect?

Depending on the features you use and the app configuration, FalconBroom may
process:

- Account details such as your email address and username, and information
  needed to authenticate you.
- Files you upload, including their contents and filenames, plus file metadata
  and profiling or inspection results. The contents depend on what you choose.
- For the browser app, files selected for upload, account-owned workflow data
  and outputs stored by the cloud API, and downloads you request. If you install
  the optional local-folder helper, its paired device ID and name, registered
  monitored-folder and delivery-folder IDs and display names, registered file
  IDs and names, registered SQLite database names and selected table names,
  schedule queue and delivery metadata, and folder/file/SQLite snapshots it
  uploads are also processed. The helper keeps selected folder, file,
  delivery-folder and database paths, database identity information, and scan
  state in a local settings file on that Windows user profile.
- Your cleaning instructions, recipes, workflow settings, processing history,
  generated outputs, and, if you use connected workflows, queue and lineage
  records linking schedules, runs and selected outputs.
- Local app preferences and session information. The desktop app uses the
  operating system's credential store for sign-in information when available;
  if unavailable, the current session may be kept only in memory. Credentials
  from older versions may remain in device storage or backups. Updating may
  sign you out as older local webview credentials are removed.
- Privacy choices, consent history, and security or operational records, which
  can include an account identifier, user-agent information, and an IP address
  inferred from a request.
- Information you choose to provide when contacting support or making a
  privacy request.

The browser app can export an account backup encrypted with a passphrase you
choose. The archive contains only recognized account-owned records and files;
it excludes sign-in credentials, local-helper pairing credentials, and the
server's `DATA_ENC_KEY`. Restore is restricted to the same signed-in account,
adds missing files, and leaves existing files unchanged. The service
temporarily decrypts a restore archive for validation before encrypting its
contents into the cloud vault. The downloaded backup is a separate local copy
that FalconBroom cannot delete. Account-owned schedule records are included;
if you chose to remember a scheduled-delivery ZIP passphrase, it is included
inside the backup archive and protected by the backup passphrase.

This source revision also contains an opt-in, service-mediated Supabase
Storage path for selected future objects. It is not connected to the browser's
ordinary upload and workflow flows, which currently use the FalconBroom API
and its DigitalOcean-backed account vault. If a deployment enables managed
Supabase Storage, those selected objects are stored in a private Supabase
bucket under account ownership; the deployed privacy notice must be updated
to describe the actual objects, purpose, retention and deletion behavior
before the path is used for customer data.

For unattended scheduled encrypted ZIP delivery, you may choose to store the
schedule's ZIP passphrase encrypted in the account workspace. The cloud service
must be able to access that passphrase to create an archive while your browser
is closed. If you do not opt in, use a delivery mode that does not require a
stored passphrase.

FalconBroom's source includes provider-neutral subscription lifecycle records
and account-deletion checks, but no payment processor is currently connected.
This framework does not process payments or store payment credentials. Before
subscriptions are offered, the deployed privacy notice must identify the
selected processor, the billing information it receives, cancellation and
retention practices, and any financial records retained after account deletion.

### Does FalconBroom use my data to train AI models?

FalconBroom currently processes cleaning instructions with local rules and
does not send your file contents or instructions to an AI model for training.

### How do I request access to or deletion of my information?

Email [elipaulcastaneda100@gmail.com](mailto:elipaulcastaneda100@gmail.com).
Tell us the email address associated with your account and what you are
requesting. Do not send your password or sensitive file contents. We may ask
you to verify your identity.

Automated Supabase account and cloud-data deletion is not available in this
beta. The source contains a feature-flagged implementation, but it is disabled
for customers and has not passed hosted end-to-end verification. Email us and
we will process your Supabase account and cloud-data deletion request
manually, as soon as reasonably possible and within any period the law
requires. We may need to verify your identity and review shared or otherwise
ambiguous data before acting. A request does not itself delete your account.
Some desktop records are not associated with an account and may remain on the
device.

If automated deletion is enabled in a future release, its server-side scope
will cover only verified FalconBroom account data and registered objects in
the managed Supabase bucket when that Storage mode is configured. Account-
scoped server temporary backup/restore artifacts are included in cleanup, but
deletion is not secure erasure. It cannot erase downloaded backups or exports,
offline desktop workspaces, files in folders selected on your computer, or
copies held by other applications or devices. Shared DigitalOcean volume
snapshots are not deleted for an individual account; their retention is
managed separately. An online paired helper may receive a best-effort request
to clear FalconBroom pairing/settings state, but it does not delete files on
your computer, and an offline helper cannot be guaranteed to receive it.

In this source revision, the local desktop backend verifies the account online
and separates new uploads, recipes, outputs, inspections, runs, snapshots,
checkpoints, drafts and upload-history entries by account and trusted project
on this device. Workflow data stays on the device; Supabase verifies identity.
Existing shared workspace and browser records are not automatically assigned
or imported. Older installers do not include this change.
Reusable workflow definitions and their run history are stored in the same
account-scoped encrypted desktop workspace. A run record can contain workflow
and input names, column names and mappings, input hashes, step summaries,
optional join settings and additional-input paths, and an output reference; it does
not store preview rows. Workflow processing is
local in the standard desktop configuration. Downloaded files are plaintext
unless you choose the encrypted ZIP option; extracted ZIP contents are also
plaintext.
Optional synthetic workflow test cases store the example input and expected
output files, case name, mappings and quality-stop expectation in the
account-scoped encrypted desktop workspace. Use synthetic data, not real
customer data. Cases are shared across versions of their workflow family and
run only when you choose. Test results are shown in the app, not saved as run
history, and tests do not create output files or approve workflow versions.
Supported XLSX workflow outputs retain workbook metadata; editing cell values
does not sanitize that metadata. Ordinary formulas are retained. A limited
subset of integer arithmetic and SUM, MIN, MAX and exact integer AVERAGE
formulas is calculated locally, with no
network requests; unsupported formulas have their cached results cleared.
Supported references, including references from other sheets, are adjusted
locally during structural edits; unsafe formulas cause the edit to be rejected.
Review calculated values and verify them in a spreadsheet application. Spreadsheet
applications may not recalculate formulas and may execute
formula effects, including external requests, when a workbook is opened.
Optional workflow reminders are encrypted in that account-scoped workspace and
include the workflow name and version, reminder time and interval, and either a
chosen folder path or a protected upload reference. They are shown inside the
app when you are signed in. Folder reminders do not scan or read the folder;
you choose an input manually. A reminder does not run a workflow, and
acknowledging one does not mean a run completed.
Separate, opt-in automatic workflow schedules are stored in the encrypted,
account-scoped workspace. A schedule includes the approved workflow version,
selected local file paths or protected uploads, worksheet selections, column
mappings, timing, and any chosen local delivery folder. While the desktop app
is open, you are signed in, and online account verification succeeds, it reads
authorized files or scans chosen folders and runs due schedules locally; a run already started
may finish after sign-out. Successfully
read local inputs are copied into the encrypted workspace on each attempt, and
those snapshots are retained. Run history and outputs are encrypted there.
Folder scans do not include subfolders; they process whole-file snapshots.
A schedule may also read an ordinary table from a
local SQLite database in a read-only transaction. SQLite may use or create a
shared-memory file beside a live database. These checks occur only while the
app is open and signed in; they are not an always-running background service.

When a scheduled input's format or columns change, the schedule pauses for
your review. The review examines column names and formats and uses fingerprints
of the input contents to check that the reviewed inputs have not changed.
If you approve, the selected mappings, formats, columns, any permission for
additional columns, and approval time are saved with the encrypted schedule.
The review expires after ten minutes; changing the input requires a new review.
Approving a schema can allow additional columns to flow into future outputs.

You can explicitly connect automatic workflows within the same account.
When an upstream run completes and passes blocking quality checks and any
configured change report, the app prepares its selected CSV output for queuing
as the next workflow's main input. Dispatch can be delayed or fail and is
retried during later schedule checks. A successful local-folder delivery is
not required for that handoff. The handoff is local to the account-scoped
desktop workspace. Other software, synced folders or explicitly chosen deliveries may
still make copies elsewhere. Processing a connected input creates an encrypted
snapshot of the selected output in the workspace.

Connection settings, pending outbox and queue entries, completion receipts,
and items you move to the dead-letter archive are stored in encrypted schedule
records. These records can include schedule, connection and run identifiers,
output names and hashes, timestamps, attempt counts, status and error messages;
error messages may include details of a failing operation. Downstream run
history records the upstream schedule and run, connection, selected output and
output hash. The operations overview displays schedule names and status,
queue and archive counts, backlog age when recorded, warnings, recent result
messages and timing. Schedule details and run history can show lineage and
additional error details. These details may reveal information about your work
even when they do not contain the original rows. Hashes are not anonymization.

Failed connected inputs remain queued for review. After reviewing the history,
you can explicitly move an item to the dead-letter archive, replay it, or
delete its archive entry. Deleting an archive entry does not delete associated
snapshots, run history, outputs, deliveries or backups. Pending connections and
referenced lineage can prevent a schedule from being disconnected or removed,
or a referenced run from being deleted, until the relevant records are resolved.
The schedule retention review does not currently list the separate connected
input snapshots for individual cleanup. Clearing the local workspace remains
subject to the exclusions described below.

An optional reconciliation ledger records the selected key column, output
column names, input identifiers and hashes of keys and rows in the encrypted
account workspace. You preview and confirm changes; it is not automatically
updated. Removing the schedule also removes its ledger, but not existing
snapshots, outputs, history or copies elsewhere. A schedule's retention review
can identify eligible runs and recorded snapshots for separately confirmed
deletion; nothing is deleted automatically and not all older snapshots are
discoverable. Originals, deliveries, backups and filesystem remnants remain.

An optional automatic change report retains a separate encrypted,
account-scoped baseline containing the selected key, column names, input
identifiers, and hashes of output keys and rows. Counts are recorded in run
history; full outputs are still produced. This baseline advances automatically
after a successful report, unlike the manually confirmed reconciliation ledger.
Removing the schedule removes its baseline but not its run history or outputs.
Hashes of keys and rows are not anonymization and may reveal information when
values can be guessed.

Optional quality rules can compare numeric columns or expected totals, and
financial matching can compare selected join keys and amounts across inputs.
Configured columns, tolerances and any entered expected total are saved in the
workflow definition. Findings can include rule details, counts and sample row
numbers in the encrypted run history; the financial checks report findings
without recording the compared cell values. Review findings and outputs before
relying on them.

Optional freshness checks use local file modification times or the newest
supported file in an authorized folder; they do not prove completeness.
Optional relationship warnings count unmatched rows in saved joins. Windows
notifications can be enabled separately for each schedule and use a generic
message without workflow names, paths or row values. Windows may retain these
notifications after sign-out and its settings may prevent them from appearing.
In the browser app, Chrome can display generic schedule notifications in the
Windows notification center while the signed-in FalconBroom page remains open.
They use the browser Notifications API, not Web Push, and do not arrive while
Chrome is closed; Windows or Chrome may retain notifications already shown.
If you explicitly choose local delivery, either an unencrypted output copy or
an AES-256 encrypted ZIP is written to that folder, which may be synced or
accessible to other software. ZIP filenames and entry names remain visible.
ZIP passphrases may be held in app-session memory, or, only if you choose,
saved in the encrypted account-scoped schedule record on this device. The
vault key is protected by Windows for the current Windows user. Malware or
someone controlling that Windows account may be able to access remembered
passphrases. Session passphrases are sent to the local desktop backend for
scheduled checks and take precedence over a saved passphrase. Without a saved
passphrase you must re-enter one after sign-out or restart; a due schedule
pauses before running without one. You can forget a saved passphrase or remove
the schedule, which also removes its saved passphrase. Deleting it does not
change existing ZIPs or erase copies in backups. Errors,
schema changes, blocking quality rules and interrupted runs pause the schedule.
Branched workflows store named outputs together in the encrypted account vault.
If you choose scheduled local delivery, selected outputs are bundled in a ZIP;
ZIP entry names remain visible. An interruption may leave a temporary copy in
the destination folder, including plaintext when encryption was not selected.
Scheduled delivery and manually saved local copies check the chosen folder
identity and use Windows directory handles to resist folder redirection during
publication. A changed folder or an older schedule without an identity requires
your reauthorization. File IDs can be reused, so this is not permanent proof of
identity across restarts or volume replacement. It does not protect against
administrators or malware running as you. Cleanup after interruptions is not
guaranteed. Run history offers individually confirmed removal of recorded
delivery temporary files and incomplete encrypted run bundles after verifying
their identities. Older unrecorded delivery files are not discoverable by this
feature, and deletion does not guarantee secure erasure.
For browser schedules, the optional Windows helper downloads queued outputs to
a registered local folder when it is running. Encrypted scheduled browser
delivery requires opting in to save its passphrase encrypted in the account
workspace, where the service can access it during processing. This differs
from desktop schedule passphrase storage, which is protected in the local
Windows profile.
You can pause, resume or remove schedules, or skip a due occurrence while
paused; removing one does not remove existing
input snapshots, outputs or history.
Saved join versions include join keys and expected additional-input column names.
The reusable definition does not retain the selected input paths; run history
records the inputs used for a particular run.
Optional input-profile comparisons examine a user-selected baseline and current
file locally and show aggregate counts and change indicators, not cell values.
Profiles sample up to 20,000 rows; an optional user-selected unique key compares
all rows in the mapped columns and reports counts only. User-selected
additional-worksheet quality rules check local workbook sheets after edits;
rules may check locally calculated formula results and report unavailable formulas
according to the selected policy. Findings contain sheet names, counts and row
numbers, not cell values. The baseline upload
is stored in the account-scoped vault. Optional output comparisons read two
protected run outputs locally; changed cell values are shown only on request
and are not stored in run history. The chosen values may be visible on screen.
You can separately choose a local folder to save an unencrypted output copy.
Such folders may be synchronized by other software, and saved copies are not
removed when the app's workspace is cleared.
Software or another person with access to the same Windows user profile and
its vault keys may still access local data; separate Windows profiles provide
a stronger device boundary.

You can preview an evidence report derived from saved workflow history and
explicitly save it as HTML, JSON or Markdown. The report excludes row values,
but may include filenames, hashes, workflow and column names, mappings, quality
findings and timestamps. Saved reports are unencrypted and remain outside the
vault and local-workspace cleanup. They are not digital signatures or proof of
delivery.

The separately confirmed **Clear local workspace** control removes FalconBroom's
local uploads, outputs, recipes, inspections, history and snapshots for all
accounts in the current desktop profile, along with abandoned lock-protected workspaces. It
does not remove active workspaces, older untracked temporary files, accounts,
other preserved profiles, consent records, exports saved elsewhere, backups,
or copies on other devices.
Deletion is not secure erasure.

This process cannot remove copies you downloaded, data stored outside
FalconBroom-managed locations, third-party copies such as files exported to
Google Drive, service audit records retained for security or operational
purposes, or provider backups subject to their retention processes. Shared team
data needed by other members is not deleted as part of one member's request.
Contact us if you need help with those copies.

## How We Use Information

We use information processed by FalconBroom to:

- Create and authenticate accounts and maintain app sessions.
- Profile, clean, transform, preview, and export files at your direction.
- Save app data and history so you can continue or review your work.
- Record privacy choices and security or operational events.
- Respond to support and privacy requests and protect the service.

We do not use uploaded content for advertising or model training, and we do
not sell uploaded files or their contents.

## Remote Services and the Website

The app uses Supabase for account authentication, including sign-up, sign-in,
and account recovery. Supabase receives account details and authentication
information needed for those functions and handles them under its own privacy
and service terms. See
[Supabase's privacy notice](https://supabase.com/privacy).

Google Analytics is disabled in this desktop release. Previous versions may
have saved an analytics preference or cookies; disabling analytics does not
necessarily remove those older cookies.

The desktop app window also uses a Content Security Policy that limits its
connections. In the standard configuration it permits the local FalconBroom
backend and Supabase. Versions with remote-service settings can also permit the
configured HTTPS remote backend when its use is allowed. This policy restricts
the interface only; it does not itself limit what the backend does.

Versions with remote-service settings let you turn individual optional
integrations and the remote backend on or off. Existing behavior is preserved
by default. Supabase sign-in remains online. If an integration is disabled,
the app blocks use of a configured remote backend because it cannot enforce
those choices on that server. Restart to switch backends; work already accepted
by a remote server may continue. HTTP lookup and audit-export URLs can target
arbitrary services independently of the other integration settings. These
controls do not prevent independently started workers, cloud-sync software,
or other applications from transmitting files.

Some integrations or remote-backend configurations may send information,
including file contents, instructions, or credentials as needed for the
requested feature, to the relevant service provider or backend operator.
The provider depends on the configuration and feature. The standard local
desktop cleaning flow does not require a hosted FalconBroom processing server.

For example, if you choose a remote source such as Google Drive, an
S3-compatible object store, or a web URL, FalconBroom accesses that source to
retrieve the file. The source provider may process connection and account
information under its own terms. These integrations are not required for local
file processing.

The browser app under `/app` and its account-related API are covered by this
notice. Separate FalconBroom marketing pages may have different hosting,
logging, cookie or analytics practices; consult the notice provided on those
pages for those practices.

## Data Sharing

FalconBroom does not sell uploaded files or their contents. Account and
authentication information is shared with the authentication provider.
Information you send for support or a privacy request may be processed by
communications providers. Remote backend operators and integration providers
may receive the information needed for the features you use, as described
above. Information may also be disclosed when required by law or when necessary
to protect users, the service, or our legal rights.

When you use a remote backend or an integration, the applicable provider and
its handling practices depend on that deployment and feature. Review your
organization's configuration before uploading confidential information.

## Retention and Deletion

FalconBroom does not currently apply one fixed retention period to all local or
cloud app data. Desktop files may remain in the app's local data directory;
browser uploads and generated data may remain in the account vault on the API's
server storage until deleted or otherwise cleaned up. Deleting a saved upload
does not necessarily remove related workflow snapshots, outputs, history,
downloaded copies, backups, helper uploads, or synced copies.

Use **Uploads** to delete a saved upload. Workflow snapshots, outputs, history
and schedule records may need separate review and deletion. On the desktop,
**Clear local workspace** performs the broader local cleanup described above;
it does not delete cloud data. Browser sign-out, removing a helper, or
uninstalling the helper does not delete cloud uploads, queued snapshots,
outputs or history. Supabase and other providers may retain information under
their own policies and retention processes. Contact us for questions about
account-related information, support requests, or provider-held data.

## Cookies, Local Storage, and Analytics

The desktop app stores preferences and session-related information locally. It
uses the operating-system credential store where available, with an in-memory
fallback if secure storage is unavailable. The browser app stores
session-related information and preferences in browser-managed storage;
per-schedule notification opt-in is stored with the account's cloud schedule.
Browser notification permission is controlled by Chrome and can be changed in
the browser's site settings. Optional Google Analytics loads in the browser app
only if it is configured and you allow it. Desktop analytics does not load in
the current desktop app. Older versions may have stored credentials or
analytics data in webview storage or backups.

## Security

FalconBroom uses authentication and other safeguards, but no software or data
transmission can be guaranteed completely secure. Data stored by the desktop
app is on the device where the app runs; uploaded files, outputs, inspections
and snapshots may be stored locally. New Windows desktop inspection records
are protected using the current Windows user profile. Existing inspection
records remain plaintext unless you choose the separately confirmed migration
in Settings. Losing access to that Windows profile can make protected records
unreadable; other software running as that user may be able to access them.
The updated Windows desktop app encrypts managed uploads, normalized uploads,
their conversion metadata, recipes, history, snapshots and outputs from
supported processing routes. In the account-isolated source revision, existing
shared files and the legacy text-generated default output are not migrated or
assigned on startup. Back up your workspace before upgrading. Earlier installers
do not necessarily include these protections.

For the opt-in large scheduled CSV/TSV mode, the desktop backend reads the
authorized input and retains the account and vault operations. A separate
Windows job-limited worker receives plaintext input and workflow options over
local anonymous pipes and returns the result for vault storage. The worker is
limited by a Windows job-memory budget derived from currently available
resources, but is not a security sandbox; plaintext also exists in memory in
the parent and worker during processing. The app removes
its FalconBroom- and Supabase-prefixed environment variables from the child,
but other inherited environment settings and same-user access remain relevant.
The job-memory limit applies only to this worker, not to the app's total memory
use. Input and output byte budgets are calculated from available device memory,
commit space and vault storage; this mode no longer uses fixed 100 MiB input,
20 MiB output or 256 MiB worker ceilings. Resource checks are estimates and
do not reserve capacity. Row, column, cell, header, CSV field-size, workflow
and worker-time limits still apply.

In the browser's opt-in large CSV/TSV mode, the input is uploaded to the
account vault and processed by a separate resource-limited cloud worker.
Authorized processing decrypts the input; plaintext can exist in server
memory and temporary processing storage. The API derives allowable input and
output byte sizes from currently available memory, commit and storage instead
of using fixed 100 MiB and 20 MiB byte ceilings. This available capacity may
vary, and uploads or runs can be rejected when resources are insufficient.
Row, column, cell, workflow and worker-time limits still apply. It is not a
local-only or end-to-end encrypted mode.

For managed Source and Joins CSV outputs, the updated desktop app uses a
bounded in-memory buffer when possible. Larger CSVs and other supported output
formats use lock-protected temporary workspaces before vault encryption.
Rollback, patch and Parquet outputs also use these workspaces. These workspaces
are not themselves encrypted and cleanup is not secure erasure.
The local desktop app avoids multipart disk spooling for its own uploads;
conversion can still require plaintext files. It can read smaller encrypted
tables in memory and normally streams ordinary downloads from an authenticated
encrypted snapshot without another plaintext staging file. Range downloads
still use plaintext staging. New workspaces have Windows access controls
restricting access to their owner and SYSTEM; they require a filesystem that
supports these controls. Older workspaces may not have those restrictions.

New local Windows desktop consent receipts, consent job metadata and managed
consent-job exports are encrypted in the desktop vault. Older receipts and job
records remain plaintext unless you separately confirm their protection in
Settings. Consent history can be downloaded as plaintext JSON or an encrypted
ZIP. ZIP filenames and sizes are visible; files become plaintext when extracted.

New local desktop audit entries are encrypted and minimize identifying details.
Their integrity chain detects changes or truncation relative to its stored head,
but cannot detect deletion or rollback of the entire store without an external
trusted checkpoint. Older audit files remain plaintext unless you separately
confirm their protection in Settings; encrypting them does not establish their
historical integrity. Back up first and close older app versions and workers
before migration. Configured audit exports, other logs and older exports may
still contain plaintext.

Other outputs, older consent records, audit data, temporary files, backups and exports may
contain plaintext. File names and some operating-system or storage metadata
may also remain visible. Processing can create plaintext temporary files or
write plaintext before encrypting it, and deleted files are not securely erased.
The local Windows desktop backend offers optional password-protected encrypted
ZIP downloads in Source and Joins. The authenticated browser app also offers
encrypted ZIP downloads for eligible account-owned outputs. Browser downloads
use a passphrase of at least 20 characters. Use a strong passphrase and retain
it separately; a lost passphrase cannot be recovered. ZIP filenames, member
names and sizes remain visible, and extracted files are not protected by the
archive. A compatible extraction tool such as 7-Zip may be needed. Ordinary
downloads are not encrypted by FalconBroom. In the browser, **Save as** uses
Chrome's user-selected file destination and saves an ordinary, decrypted copy
there; **Save to folder** streams a selected output into a folder the user
chooses. Both copies are outside the account vault and are not removed by
FalconBroom. Folder saving checks for a same-name file before creating it, but
the browser cannot make this check-and-create operation atomic against another
process changing the folder. An interrupted save can leave an incomplete copy
in the chosen folder.
The browser's Settings also export and restore passphrase-encrypted logical
account backups. A lost backup passphrase cannot be recovered. These backups
do not recover the server encryption key, and cannot restore cloud data if the
service has lost `DATA_ENC_KEY`; keep independent encrypted-volume backups.
After restore, a local helper must be paired again. Backup files saved on a
device or synced folder are outside FalconBroom's control.
Abandoned lock-protected workspaces are removed on startup, but active
workspaces, older untracked temporary files and other remnants may remain.
In this source revision, Settings can export a passphrase-encrypted recovery
file for the current desktop vault. Save it outside FalconBroom app data and
keep a long, randomly generated passphrase separately. The recovery file
contains the vault key, not the data; back up the encrypted files separately.
The app stores a Windows-protected record of the export location and checksums
locally to check the recovery export before app-data deletion.
Some records protected directly by Windows may still require the original
Windows profile. If the key is missing or cannot be unlocked, startup offers a
confirmed fresh profile that preserves the existing profile, or import of a
matching previously exported recovery file. A file cannot be exported after its
key has been lost. Settings lets you select a preserved profile; close older
app versions and workers and restart after switching. Restoring a recovery key
requires matching encrypted records or audit data and does not verify every
file's contents.

The updated uninstaller warns that deleting app data removes files and keys,
and requires a verifiable recovery export for each profile with a usable vault
key. Deletion is blocked if a key is missing, an export cannot be verified, or
app data is redirected or inaccessible. It cannot verify that you retained the
passphrase or a data backup. Older uninstallers do not have this protection.
Close all app versions and workers before uninstalling, and do not reopen them
until uninstall completes.
The app's security and storage configuration can differ when a remote
backend is used. Do not upload sensitive data during the beta unless you have
independently assessed the configuration and risks.

### Browser app and optional Windows local-folder helper

The browser app uses Supabase for sign-in and the FalconBroom API for account
data and file processing. Under the current deployment design, the browser
interface is served through Vercel and the file-backed API and workflow worker
run on a DigitalOcean Droplet with persistent storage. The API stores managed
account data encrypted at rest using a server-side key. The server and worker
must decrypt authorized data to process it; encryption at rest does not prevent
access by someone who compromises the running service, has privileged server
access, or obtains the encryption key. The cloud service may retain uploads,
workflow definitions and settings, checkpoints, schedules, run history,
outputs, queue entries and related metadata on that storage. Correct retention,
access controls, backups and key handling depend on the actual deployment.

When you select a file or a folder's files in the browser, the selected
supported files are transmitted individually to the API and stored as
account-owned uploads. Folder hierarchy is not preserved. Scheduled workflows
use the uploaded copies and do not read changing files on your computer.
The optional large CSV/TSV mode also uploads the selected file to the account
vault; the cloud worker processes it under dynamically calculated memory and
storage byte budgets, plus row, column, cell, workflow and execution limits.
Output downloads are decrypted for your authenticated request. An ordinary
download or Chrome **Save as** copy is a plaintext file outside FalconBroom's
vault; encrypted ZIP downloads protect the archive with the passphrase you
provide, but not its visible filenames, sizes, or files after extraction.

Browser notifications are optional and configured per schedule. If enabled,
Chrome asks for notification permission. Messages are generic and do not
include workflow names, paths or row values. These notifications are checked
while the signed-in FalconBroom page is open; they do not use Web Push and are
not delivered while Chrome is closed. Chrome and the operating system control
whether notifications appear or remain in their notification history.

The optional Windows local-folder helper is a separate program, not required
for ordinary browser uploads or schedules. After you install and explicitly
pair it, the helper runs as your signed-in Windows user, scans only the
supported files directly inside folders you choose, and uploads changed file
snapshots to your account vault. It does not scan subfolders. It can also
monitor explicitly selected local files without scanning their containing
folders. For SQLite, it
opens a registered database read-only, reads selected tables, and uploads CSV
snapshots; the database itself stays on the computer. A database or WAL can be
up to 100 MiB, and each table snapshot is limited to 20 MiB, 100,000 rows and
1,000,000 cells. Large CSV/TSV folder schedules stream files to the API, which
derives byte budgets from current server memory and storage before upload and
execution. The helper's local settings file
contains selected folder/database paths, database identity and scan/retry
state; its separate device credential is stored in Windows Credential
Manager. The server stores a hash of that credential plus device,
folder/database-registration, delivery and schedule-queue metadata. Removing
a monitored or delivery folder, or revoking the helper, pauses dependent
schedules, but does not automatically erase previously uploaded snapshots,
outputs or history.
Uninstalling the helper does not delete its local settings file or cloud data.
Revoke the pairing and review/delete retained cloud data separately. The
helper only runs while that Windows user is signed in and the computer is
awake. Its loopback protections do not defend against malware already running
as that user or compromise of the trusted FalconBroom website.

## Your Choices and Rights

Depending on applicable law, you may have rights to request access to,
correction of, deletion of, or a copy of personal information, or to object to
or restrict certain processing. Where the Utah Consumer Privacy Act applies,
these include rights to confirm processing, access, request correction, delete
personal data you provided to the controller, obtain a portable copy of data
you provided, and opt out of sale or targeted advertising, subject to the
law's conditions and exceptions.

To make a request, including an opt-out request, contact us using the details
below. We may need to verify your identity and may be unable to remove
information that must be retained by law or is held in a provider's systems
subject to its own processes. We may not have access to data stored only on
your device or controlled by another organization; contact that organization
where appropriate.

## Changes to This Notice

We may update this notice as FalconBroom changes. An updated app may include a
revised notice with a new "Last updated" date. Review the notice periodically.

## Contact Us

For privacy questions or requests, contact
[elipaulcastaneda100@gmail.com](mailto:elipaulcastaneda100@gmail.com).
