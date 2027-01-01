# Using the Windows desktop app

This guide describes the current source revision with the local desktop
backend. A published installer may be older and may not include these features.
Use synthetic or non-sensitive data during beta evaluation, keep original files
and backups, and verify results. Sign in with an account; account verification
requires an internet connection. The app's interface and services may change.

The navigation contains **Source**, **Uploads**, **Joins**, **Workflows** and
**Settings**. Workflows is available in the account-isolated local desktop
configuration, not with a configured remote backend. Team sharing is disabled.
Browser-specific uploads, Save as, browser notifications and the optional
Windows folder helper are described in the separate
[browser user guide](browser-user-guide.md).

## Source

1. Select **Upload file** and choose a file. Inspect the **Raw data grid**;
   for XLSX, choose the worksheet. Use the page controls for additional rows.
   **Profile data** and **Suggest columns to clean** provide local analysis.
2. The **Custom revisions** dialog opens after an upload. Enter a
   **Plain-English instruction** and choose **Generate JSON**. Review the
   generated steps, explanations and preview; the interpretation may differ
   from your instruction. You can show and edit the recipe JSON.
3. Use **Preview** before **Apply**, then inspect the output. Saving and
   approving a recipe and running or downloading it are separate actions.
   A preview is not a guarantee of the complete result.
4. To reuse supported steps in Workflows, enter a workflow name and select
   **Save as workflow**. Alternatively, close the dialog and use **Start a
   blank workflow** with a CSV, TSV or supported XLSX. Review and approve the
   draft in Workflows before running it.

Source's **Runs and lineage** and **Saved checkpoints** are separate from
reusable workflow history. A checkpoint restores saved draft settings, not
proof that processing completed. The Google Sheets export button is not
connected. Ordinary downloads are unencrypted; where offered, select
**Download encrypted ZIP** and supply a strong passphrase for an encrypted
archive. Extracted files are not encrypted by the archive.

## Uploads

Use **Refresh uploads** to list saved uploads for the signed-in account.
**Open** returns an upload to Source; **Use as left** and **Use as right**
select inputs in Joins. **Profile** and **Refresh** inspect the saved input.
**Find duplicates** helps review possible duplicates before choosing what to
remove. **Delete** removes the selected managed upload; it does not necessarily
remove related run outputs, history, downloads, delivered copies or backups.
Downloads and metadata exports can contain sensitive data and are not protected
by the vault once saved elsewhere.

## Joins

1. Select or upload the left and right inputs. **Suggest joins** offers
   candidate keys; suggestions are not proof that the data matches.
2. Choose left and right keys, review the composite key pairs and select the
   join type. Set sample size, suffixes, conflict preference and optional
   rename mappings as appropriate.
3. Select **Preview Join**. Check row counts, sample rows and unmatched
   samples, then choose an export format and **Export Join**. Review the
   complete result before relying on it; samples may not reveal every issue.
   The ZIP option protects the archive, not extracted files or existing copies.

The Joins tab's immediate join is separate from joins saved in a reusable
workflow. Automatic schedules use only the joins saved in an approved workflow
version. See [workflow testing](workflow-testing.md#4-test-a-saved-join).

## Workflows

1. Create a draft from Source, select it under **1. Choose a workflow** and
   inspect its steps. Add supported edits, transformations, quality rules,
   saved joins or branches as a new draft version when needed. Review and
   explicitly approve a draft before a run. Older versions remain unchanged.
   The workflow selector groups versions by family; select a family version
   using its version and status badge. Archived versions are hidden unless
   **Show archived versions** is selected. An approved version shows its
   configuration above the editing options. A draft can be compared with
   another available family version using **Compare this draft with another
   version**. When you create a draft here, the selected base is remembered
   for that session. Parent relationships are not stored, so after leaving
   the session choose the base yourself; version numbers do not prove which
   version was used.
2. Under **2. Upload and match your data**, choose a file, upload it, select a
   worksheet if needed and check every mapping and join input. Suggestions
   require your acceptance.
3. Select **Validate and review**. Check the sample, step results and quality
   findings, then **Confirm and run**. Reviews expire after ten minutes; a
   changed input or mapping needs another review. Blocking rules require an
   explicit manual override where offered; schedules cannot override them.
4. Use **Workflow run history and export** to inspect results, compare
   eligible runs and download outputs. CSV values beginning with `=`, `+`,
   `-` or `@` may be interpreted as formulas by spreadsheet software. XLSX
   formulas and metadata can also have effects or disclose information; review
   them before opening or sharing.

The step indicator links to each phase, and the next-action bar stays visible
while scrolling. Both are guidance, not confirmation that validation or
processing succeeded. The review summary lists the input, mappings, joins,
quality findings and output type before the detailed previews. Expand optional
details when needed to review supported formats and limits.

Optional synthetic test cases check versions without approving them, creating
output files or adding run history. Reminders prompt a manual review; they do
not run a workflow or scan a reminder folder. See the detailed
[workflow testing guide](workflow-testing.md) for examples, supported
operations and limits.

### Automatic schedules

In **Automatic workflow schedules**, select an approved version, inputs and
mappings; choose a fixed interval or a calendar schedule and explicitly
authorize it. Only saved joins in that version run. Scheduled checks occur
roughly once per minute while the app is open, you are signed in, and online
account verification succeeds. Missed occurrences are caught up once; a run
already started may finish after sign-out. This is not a background Windows
service. Pauses, failures and interruptions require review before resuming.
The schedule form groups input, timing, optional processing and delivery
settings. Schedule alerts link to related run history when available, or to
the history section when the referenced run is not listed.

- Select an uploaded vault input, an exact local file, a local folder or a
  SQLite table. Folder inputs are processed as whole-file snapshots;
  subfolders are not scanned. A 60-second settling period is not
  proof that another program has finished writing. Folder joins match
  case-insensitive filename stems and require a main input folder.
- SQLite reads an ordinary table in a consistent read-only transaction,
  including committed WAL data. Views, virtual tables, generated columns and
  BLOBs are unsupported; SQLite may use or create a shared-memory file. The
  database and WAL are each limited to 100 MiB, and the CSV snapshot to
  20 MiB, 100,000 rows, 200 columns and one million cells.
- The opt-in **Allow large scheduled CSV/TSV inputs** mode applies only to
  one local file or folder, with a size budget based on current device memory,
  commit space and vault storage, with trim, rename,
  drop-column and delete-row operations. It excludes joins, branches, quality
  rules and other transformations. There are no fixed input or output byte
  ceilings in this mode; available resources are rechecked for each run and
  can prevent processing. Inputs remain limited to 100,000 rows, 200 columns,
  one million cells and 1 MiB of UTF-8 headers, and the normal CSV field-size
  limit still applies. A separate Windows worker receives a memory limit
  derived from available resources. The vault drives retain a 512 MiB free
  space reserve; resource checks do not reserve capacity. Other uploads and
  formats retain their existing limits.
- Snapshots, run history and managed outputs are stored in the account vault.
  Optional delivery is either an unencrypted local copy or an encrypted ZIP;
  ZIP names and entry names remain visible. A remembered passphrase is stored
  in the vault, while a session-only passphrase must be re-entered after
  sign-out or restart. Existing destination files are not overwritten.
- **Review retention cleanup** previews candidates by age or count; deletion
  is individual and confirmed, not automatic. Removing a schedule removes its
  retention review and reconciliation ledger, not its existing snapshots,
  history, outputs or external copies.
- A reconciliation ledger compares eligible completed non-branched output
  snapshots after explicit preview and confirmation. Freshness and optional
  saved-join relationship warnings are informational and limited; timestamps
  do not prove completeness. Windows notifications are an opt-in per schedule,
  contain a generic message, and depend on Windows settings. They may remain
  visible after sign-out.
- Optionally choose an output key for automatic change reports on a
  non-branched schedule. Full outputs are still generated; counts compare
  each output with the previous output for the same input. Keys must be
  unique and nonempty. The separate encrypted baseline supports at most
  200 inputs and 10,000 rows total; removing a whole input file is not
  reported. The report compares cell text values, not workbook formatting or
  metadata, and does not support formula cells in the selected output sheet.
  The baseline advances when the report succeeds, before optional delivery.
  A failed report pauses delivery. After an interrupted folder
  run, inspect history and delivery before retrying; retries can duplicate
  outputs or deliveries.
- The **Operations overview**, between **Workflow reminders** and **Automatic
  workflow schedules**, summarizes due checks, upcoming checks within seven days,
  paused schedules, known warnings, connected queue and dead-letter counts,
  oldest backlog age, outbox dispatches awaiting recovery, and each schedule's
  latest successful time and duration. Use the section navigation or overview
  filters to find schedules, then select **View schedule and actions** to manage
  one. Upcoming checks exclude checks already due. The overview does not count
  files waiting in a folder or guarantee that a run's output was reviewed.
  **Needs attention** includes paused schedules, inputs awaiting review,
  freshness, relationship and quality warnings, and connected backlog items;
  it is not a comprehensive error or completeness check. An unrecorded
  backlog age does not establish that no work is waiting.
- A changed input format or column set pauses a schedule for **Review changed
  input schema**. Review the old and new columns, formats and suggested main
  column mappings; suggestions are not applied automatically. Explicitly
  approve any additional columns and the mapping, then resume the schedule.
  Approval is bound to the exact current input contents and expires after ten
  minutes. If an input changes during review, start the review again. Saved join
  keys cannot be remapped here; update and approve a workflow version instead.
- Automatic schedules can be connected after the upstream schedule has a
  successful run. Select a single CSV output, or one named CSV branch output,
  and a downstream schedule. The connected output replaces the downstream
  schedule's main input; saved join inputs remain as configured. An upstream
  run enters the encrypted, account-scoped outbox only after
  workflow completion, blocking quality checks and any configured change
  report pass. Optional delivery to a local folder is not a connection gate.
  Outbox dispatch is retried during later schedule checks and is idempotent if
  the downstream queue write succeeded before an interruption. The app verifies
  stored output digests and avoids re-running a verified completed downstream
  run after interruption. Run history records the upstream schedule, run,
  selected output and digest as lineage.
  Connections are cycle-checked and limited to one incoming connection per
  downstream schedule. Folder, SQLite and large-file downstream schedules are
  not supported. An output schema change pauses the downstream schedule for
  explicit review. Failed queue items remain pending with attempt and error
  details; after reviewing history, explicitly skip an item to archive it,
  replay an archived item, or delete an archived record. Skipping does not
  erase its run history or outputs. Disconnect only after pending and archived
  items are cleared; remove either schedule only after disconnecting it.
- An approved workflow with saved joins can be given a one-to-one financial
  match in a new draft version. It checks exact join keys and amounts after
  input cleaning, reporting missing or duplicate keys, invalid amounts and
  differences. Choose warning or blocking severity and use a shared currency
  or unit. The underlying join still rejects duplicate right-side keys.

For folder matching, recovery after interruption, calendar time zones,
retention, reconciliation, SQLite and size limits, follow the
[schedule tests](workflow-testing.md#9-test-reminders-and-automatic-schedules).
Inspect history and any destination before retrying: duplicates are possible.

The **Evidence report** in run history can be previewed and explicitly saved
as HTML, JSON or Markdown. It contains run metadata, not row values, but names,
hashes, mappings and findings can be sensitive. Saved reports are unencrypted;
they are not digital signatures or proof of delivery.

## Settings

- Manage sign-in, account details, theme and the draft privacy notice. A
  credential-storage warning means the session may be temporary and previously
  saved credentials may need manual removal.
- Review **Optional remote services**. Disabling integrations does not make
  authentication offline or control other applications, synced folders or
  work already accepted by a remote service.
- Under **Desktop vault recovery**, export the passphrase-encrypted recovery
  key outside app data and retain its passphrase separately. The key is not a
  data backup: also back up the encrypted files and test recovery using copies.
  Some Windows-protected records may require the original Windows profile.
- Back up first and close older versions and workers before using the separate
  controls to protect older inspection, consent, consent-job or audit records.
  These actions do not erase old copies or backups.
- **Clear local workspace** affects all accounts in the current desktop
  profile, not just the signed-in account. Read its confirmation carefully:
  active workspaces, older untracked temporary files, accounts, consent
  records, external downloads and backups are not removed. Deletion is not
  secure erasure, and local cleanup does not delete the online account.

See the [draft privacy notice](customer-privacy-notice-draft.md) and
[security notes](security.md) for data handling, recovery and limitations.
