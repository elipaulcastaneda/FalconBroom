# Testing Workflows in the Windows desktop app

This walkthrough is for the Windows desktop app. For browser-specific tests
covering uploads, browser saves and notifications, account backups, helper
inputs and scheduled local-folder delivery, use the
[browser and local-helper testing guide](browser-testing.md).

This guide describes the current source revision and a desktop installer built
from it. An older published installer may have different buttons or features.
Sign in to the desktop app and use **synthetic, non-sensitive data**. Keep
originals and backups: the app is beta software. Free sufficient disk space
before installing or running it.

## Prepare example files

Create these UTF-8 files with a text editor. Save them with the `.csv`
extension, not `.txt`. Names and capitalization matter in the examples.

`orders.csv`:

```csv
ID,Amount,Status
1,10,open
2,20,closed
3,30,open
```

`regions.csv`:

```csv
ID,Region
1,West
2,East
3,North
```

`duplicate-orders.csv`:

```csv
ID,Amount,Status
1,10,open
1,20,closed
3,30,open
```

`expected-open.csv`:

```csv
ID,Amount,Status
1,10,open
3,30,open
```

You can create a synthetic XLSX workbook in Excel or another spreadsheet
application using the same three columns and rows as `orders.csv`. Name the
sheet `Orders`, add another sheet named `Notes` with the same headers, and
save it as `orders.xlsx`. Each sheet selected for use as a workflow table
needs unique, non-empty text headers in its first row. Keep this simple test
workbook free of charts, rich text and other unsupported features.

For larger synthetic examples, see the [toy procurement and online-order
dataset](../samples/toy_workflow_test_data_20261225/README.md). Its catalog has
one row per SKU; order and procurement files repeat SKUs and cannot be used as
the right side of a SKU join without first creating unique right-side keys.

## 1. Create, approve and run a blank workflow

1. Open **Source**. Under **Data file and task setup**, click **Upload file**
   and select `orders.csv`. The **Raw data grid** should show the three columns.
2. Below the grid, under **Start a blank workflow**, enter `Orders test` in
   **Workflow name** and click **Save blank workflow**. The app saves a draft.
3. Open **Workflows** and select `Orders test` under **1. Choose a workflow**.
   Expand **Inspect steps, joins, branches and editing options**. It should say
   there are no initial cleaning steps and list `ID`, `Amount`, and `Status`.
4. Below the inspection section, under **Approve this draft**, check
   **I reviewed the steps and want to approve this version**, then click
   **Approve workflow version**.
5. Under **2. Upload and match your data**, choose `orders.csv` as **New data
   file** and click **Upload and match columns**. Check all three mappings.
6. Click **Validate and review**. In **3. Review before running**, compare
   **Before** and **After**: both should contain the same three rows. Review
   the results and click **Confirm and run**.
7. Go to **History & export** at the top or scroll to **4. Workflow run history
   and export**. Find the completed run and click **Download CSV**. Open the
   downloaded file and verify its three rows.

The review expires after ten minutes; changing an input or its mappings also
requires another review. The review tables show at most the first five rows,
so inspect the actual output too.

The workflow selector groups versions by family. Select a version and check
its status badge; archived versions appear only when requested. The step
indicator and **Next action** should follow selection, input matching, review,
and a completed manual run. Use the step links and sticky next-action link to
jump to the corresponding sections. These are guidance, not proof of success.
In review, verify that the summary matches the selected input, mappings, joins,
quality findings and output type before checking the detailed previews.

After creating a derived draft, expand **Compare this draft with another
version**. While the tab remains open, the selected base should be shown;
expand a changed section to inspect both configurations. After reopening the
tab, select the base yourself: parent relationships are not stored, and the
previous version number is not necessarily the parent. Confirm a different
family is not offered and that comparisons do not alter either version.

## 2. Test quality rules

1. Select the **approved blank version** of `Orders test`. Expand **Inspect
   steps, joins, branches and editing options**, then **Data-quality rules for
   a new version**.
2. Select **Column values are unique**, enter `ID` as **Output column**, and
   select **Stop the run unless I choose to continue** under **If it fails**.
   Click **Add rule**, then **Save rules as a new draft version**.
3. Select the new draft in **Workflow**, inspect its rule, confirm approval and
   click **Approve workflow version**.
4. Upload and match `orders.csv`, then click **Validate and review**. There
   should be no blocking uniqueness failure. Cancel the review if you do not
   want to create a run.
5. Upload and match `duplicate-orders.csv`, then validate again. The review
   should report a uniqueness failure; **Confirm and run** should be disabled
   until the explicit override checkbox is selected. For this test, leave it
   unchecked and click **Cancel**.
6. Optionally repeat with **Warn only** in a separately saved, approved version:
   the warning should be visible without blocking confirmation.

The optional allowed-failure percentage fails only when the failure rate
**exceeds** the threshold. Additional worksheet rules require an uploaded XLSX
and selected main sheet. Rules apply at review and run; automatic schedules do
not permit overriding a blocking failure.
Financial column comparisons and expected totals use decimal arithmetic with
up to six decimal places and require values in the same currency or unit.
They treat blank, malformed and formula cells as failures. Test both warn and
block severities with matching and mismatching values before using real data.
For a row comparison, also include one mismatched row and one invalid row in
the same file: the finding should count and identify both without displaying
their values.

## 3. Test transformations and structural edits

1. Select the **approved blank version**, not the quality-rule version, so the
   examples remain independent. Under **Inspect steps, joins, branches and
   editing options**, expand **Add a transformation to a new version**.
2. Choose **Filter rows (keep or remove)**; set **Column name** to `Status`,
   **Mode** to **Keep matching rows**, **Condition** to **equals**, and
   **Value** to `open`. Click **Save transformation as a new draft version**.
3. Select the resulting draft, inspect it, and approve it. Upload and match
   `orders.csv`; click **Validate and review**. **After** should show only IDs
   `1` and `3`. Click **Confirm and run** and verify the downloaded CSV matches
   `expected-open.csv`.
4. To test an edit separately, select the approved blank version again. Under
   its inspection section, expand **Add a structural edit to a new version**.
   Choose **Insert a blank row**, enter row `2`, and click **Save edit as a new
   draft version**. Approve the new version and review `orders.csv`. A blank
   row should appear before ID `1`. Row 1 is the header.

The general transformation editor's filter, replace, split, merge, calculate,
group and pivot operations are for tabular inputs, not XLSX. The separately
labelled **Advanced Source-compatible transformation** accepts certain
supported steps on XLSX. Structural edits have additional workbook and formula
restrictions; always review the result.

## 4. Test a saved join

1. Select the approved blank version. Upload and match `orders.csv` under
   **2. Upload and match your data**.
2. Check **Join another file after cleaning**. Under **Join inputs**, choose
   `regions.csv` as **Second data file**, then click **Upload second file**.
3. Set **Cleaned output join column** to `ID`, **Second file join column** to
   `ID`, and **Join type** to **Keep all cleaned rows (left)**.
   The join summary should show both selected keys and identify the second
   input as the right side. Right-side keys must be nonempty and unique.
4. Click **Save joins as a new draft version**. Select the new version,
   inspect the saved join, and approve it.
5. Upload and match `orders.csv` again. The saved join is enabled; upload
   `regions.csv` again as the second file. Click **Validate and review**.
   Expect three matched rows, with `right.ID` and `right.Region` columns and
   regions West, East and North. Confirm and run, then verify the CSV download.

For each run, upload every saved join input again. Additional input keys must
be non-empty and unique; matching is exact. A joined result is CSV: XLSX
formatting and formulas are not preserved, and selected XLSX join sheets cannot
contain formulas.

## 5. Test visual branches and named outputs

1. Select the approved blank version. Expand **Inspect steps, joins, branches
   and editing options**, then **Configure branches and named outputs**.
2. In **Visual branch editor**, click **Add transformation node**. Set
   **Identifier** to `open_rows`, **Input stage** to `main`,
   **Transformation** to `filter rows`, **Column** to `Status`, **Mode** to
   `keep`, **Condition** to `equals`, and **Value** to `open`.
3. Under **Named outputs**, keep the existing `result` output and its `result`
   stage. Click **Add named output**, enter `open`, and choose `open_rows` as
   its **Stage**.
4. Click **Save as new draft version**, select the new draft, inspect and
   approve it. Upload and match `orders.csv`, then **Validate and review**.
   Expect `result` to show three rows and `open` to show IDs `1` and `3`.
5. Confirm the run. In **History & export**, download each named CSV and
   verify its rows. Named outputs are CSV, including for supported XLSX inputs;
   XLSX branch input sheets cannot contain formula cells.

## 6. Save and run a synthetic test case

1. Select the approved **filter** version from section 3. Directly below
   **Inspect steps, joins, branches and editing options**, expand **Synthetic
   workflow test cases**.
2. Enter `Open rows` as **Test case name**; choose `orders.csv` for
   **Synthetic main input** and `expected-open.csv` for **Expected synthetic
   output**. Leave the optional mapping blank.
3. Check **I confirm these files contain synthetic data**, then click **Save
   test case**. On the saved case, click **Run on version ...**. Expect
   **Passed**, matching columns, two actual and expected rows, and no
   different cells.
4. To verify a failure, save a second case using `orders.csv` as the expected
   output. Run it on the filter version: it should report **Failed** and
   differing row counts. Delete the deliberately incorrect case with its
   **Delete** button if desired.

Cases are shared across versions of a workflow family. Running a case does
not approve a version, write an output file or add run history. A saved-join
case needs each synthetic join input; a branch case needs a CSV expectation
for every named output. An XLSX input without joins uses an XLSX expected
workbook. Comparisons do not check workbook formatting or all workbook
metadata. Each file is limited to 512 KiB and all files to 2 MiB.

## 7. Test XLSX creation and output

1. In **Source**, click **Upload file** and select the synthetic `orders.xlsx`.
   In **Raw data grid**, choose `Orders` under **Worksheet preview** if
   prompted. Check the header and row preview.
2. Under **Start a blank workflow**, enter `Workbook test` as **Workflow name**
   and type `Orders` in **Worksheet name (required for multi-sheet XLSX)**.
   This is a separate field from the preview selector. Click **Save blank
   workflow**.
3. In **Workflows**, select and approve the new draft. Choose `orders.xlsx`
   under **New data file**, click **Upload and match columns**, and select
   `Orders` under **Worksheet**. Check mappings, then **Validate and review**.
4. Confirm the rows and run. In history click **Download XLSX**. Open the
   downloaded workbook in a spreadsheet application and verify the `Orders`
   sheet and the retained `Notes` sheet. The original workbook is not edited.
5. Optionally create a structural-edit version, upload the workbook again,
   select `Orders`, and choose **Additional worksheet: Notes** under the edit
   **Target**. Save, approve and review before running.

Not every XLSX feature is supported. Workbooks with unsupported features are
rejected rather than silently converted. Formula results may need recalculation
in spreadsheet software; verify them, and open only trusted workbooks.

## 8. History, comparisons and exports

In **History & export**, select **Refresh history** if needed. Each completed
run has **Run details** and its output action. Use **Download CSV** or
**Download XLSX** according to the actual output; saved joins and named
branches produce CSV. **Save unencrypted copy to a local folder** is a
separate plaintext operation. Download options can enable an encrypted ZIP;
keep its passphrase separately and verify you can open it with a compatible
tool. ZIP entry names remain visible.

To test **Compare output values**, create two completed runs in the same
workflow family, open that section, choose **Earlier run**, **Later run**,
`ID` as **Unique key**, and one or more **Columns to compare**. Click
**Compare counts**; showing changed values is optional. Inputs with duplicate
or empty keys are unsuitable for keyed comparisons.

To test individual deletion, first save any output you need, then select
**Delete run and vault output** on a completed, failed or blocked run and
confirm. The entry and its vault output disappear; other runs remain. The run
can no longer be downloaded or compared, and future comparison baselines may
change. Started or interrupted runs cannot be deleted. Review and remove any
incomplete failed-run bundle in **Review interrupted workflow files** first.
Schedule results and comparisons stored in other runs may still reference the
deleted run. Downloads, delivered files, backups and filesystem remnants are
not erased; deletion is not secure erasure. A minimal protected used-review
marker remains to prevent replay.

Ordinary downloads and local copies are unencrypted. CSV values beginning with
`=`, `+`, `-` or `@` may be interpreted as formulas by spreadsheet software.
XLSX output can retain workbook metadata; inspect it before sharing.

## 9. Test reminders and automatic schedules

**Reminders are not automatic runs.** Select an approved version and scroll to
**Workflow reminders**. Choose **Use the uploaded vault file above** after
uploading a file, or **Choose a local folder** and **Choose folder**. Set
**First reminder** a few minutes in the future, select **Repeat**, and click
**Save reminder**. Keep the app open and signed in. When due, use **Open for
review** or **Acknowledge reminder**; acknowledging does not run anything.
Remove the test with **Remove reminder**.

For an actual automatic test, upload and match `orders.csv` using the approved
blank version. Scroll to **Automatic workflow schedules**, choose **Use the
uploaded vault input above**, and set **First automatic run** a few minutes
ahead. Leave local delivery unchecked for this test. Check **I authorize
automatic runs with these inputs, mappings and delivery settings**, then click
**Save automatic schedule**. Keep the app open and signed in with online
account verification available; checks occur roughly once a minute. Look for
the schedule's **Last result** and its run in history. Try **Pause** and
**Resume**, then **Remove automatic schedule** to stop future runs.
Check that the schedule form groups inputs, timing, optional processing and
delivery, and that schedule issues link to the related history item when it
is present. Missing history records link to the history section instead.

Automatic schedules use only joins saved in the selected approved version, not
unsaved manual joins. Missing files, schema changes, blocking rules and errors
can pause them. Inspect history before resuming an interrupted run.
For a saved-join schedule, optionally select **Warn when saved joins contain
rows with no matching key**. A completed run with unmatched rows displays a
relationship warning; this does not block the run or delivery. Counts cover
join stages, so a row may be counted in more than one stage. Warnings are
shown in the app while it is open and signed in.

To test schema approval, create an exact-file schedule and change its header
while keeping the source file stable. The next due check should pause with
`schema_review_required`. Click **Review changed input schema**, inspect old
and new columns/formats, select a mapping for every required main column, and
explicitly approve additional columns if needed. Change the file after review
to verify the old review token is rejected; review again, approve, then resume.
Confirm the unchanged workflow version runs with the approved mapping. For a
folder schedule, test with a changed candidate and verify it is retried first
after approval without being marked processed. A change to a saved join key
must remain blocked until a compatible workflow version is approved.

To test connections, first create two active schedules using CSV-compatible
approved versions. Run the upstream schedule successfully, then use **Connect
automatic workflows** to select it and the downstream schedule. For a branch
workflow, select one named output. Trigger another upstream run and verify a
single item appears in the downstream backlog; run a tick and check that the
downstream history names a completed run and the queue clears. Confirm another
tick does not duplicate that upstream run, and verify another account cannot
connect either schedule. Attempt a cycle and confirm it is rejected. Test an
output with missing required downstream columns and confirm the downstream
schedule pauses for schema review. Disconnect only after the backlog is empty.
Interrupted downstream runs require inspecting history and any output before
retrying or moving the item to the dead-letter archive; a verified completed
run is acknowledged instead of rerun.

The connection success gate requires workflow completion, passing blocking
quality rules and success of any configured change report; optional local
delivery is not part of that gate. With an incremental key, run the upstream
once to establish its baseline, connect it, then change the source so the
output has duplicate or blank keys. The next run should show
`change_report_failed`, retain the run in history with a failed gate, and add
no downstream queue item.

To test a queued item surviving restart, pause the downstream schedule after
connecting it, run the upstream, then close and reopen the app. Check that
the queued item remains before resuming the downstream schedule. Dispatch may
already have completed immediately after the upstream run, so this alone does
not test recovery of an interrupted outbox dispatch. The automated test in
`tests/test_reusable_workflows.py` constructs a pending outbox after a queue
write and verifies that recovery does not add a duplicate.

The overview should report pending counts, oldest backlog age, dead letters,
outbox items awaiting dispatch, last successful time and duration. In the downstream
schedule, use **Skip to dead-letter archive** on a pending item, then verify
that it leaves the active queue and appears in the archive. **Replay** should
put it at the head of the queue and permit processing; **Delete archived item**
requires a separate confirmation. Run history should show upstream schedule,
run, selected output and digest lineage for the downstream run. A downstream
run that completed but failed its configured change report must not be
acknowledged as success; inspect it and explicitly skip or resolve it rather
than blindly rerunning.

To try freshness alerts, choose a local input, set a threshold in hours and
save the schedule. Make the file older than that threshold and keep the app
open and signed in. The schedule shows a warning at an idle check; update the
file and check that the warning clears. For a folder, the newest supported file
determines freshness; empty or unavailable folders also warn. Vault inputs are
not checked. One monitored schedule is checked per idle poll and due work takes
priority, so checks can be delayed. Paused schedules are not monitored.

Use **Turn on Windows notifications** on the saved schedule to opt in. A new
freshness or relationship warning, or a schedule pause, can display a generic
Windows notification without names, paths or row values. Test on an installed
Windows build with notifications enabled in Windows settings; Windows may keep
notifications after sign-out. Turn them off using the same schedule control.

### Reconciliation and SQLite inputs

For one-to-one financial matching, first save and approve a workflow with a
join. Under **Financial matching for a new version**, select the join, enter
the amount column on each side, choose a nonnegative tolerance and a warning
or blocking severity, then save and approve the draft. The check compares
exact join keys and decimal amounts after the relevant input cleaning and
before the join. Values must use the same currency or unit and at most six
decimal places. Review synthetic inputs with a missing key on each side, a
duplicate, an invalid amount and a difference above the tolerance. Findings
show counts without values; blocking checks require a manual override and
stop automatic runs. The existing join independently rejects duplicate
right-side keys, even when the financial check only warns.

For a completed non-branched automatic run with a recorded output digest, expand **Reconciliation ledger**,
choose an output key and per-file or global key scope, and load completed runs.
Preview and confirm a ledger update. Run changed data and preview again to see
added, changed and removed counts. Keys must be nonempty and unique within each
input; global scope also rejects duplicates across inputs. Removing a previously
tracked input requires its own preview and confirmation. Deleting the schedule
also deletes the ledger; originals and run outputs are not changed. Ledgers are
limited to 200 inputs and 10,000 rows and store value hashes encrypted per account.

To try SQLite, create a local test database with an ordinary table whose column
names match an approved workflow, select **Read a SQLite table**, choose the
database and table, and save the schedule. Confirm the completed output reflects
committed rows, including rows in a live WAL. For a saved join, SQLite can be
selected as a join input; changing that table triggers another folder-input
run at the next check. Database and WAL sizes are each capped at 100 MiB and the
CSV snapshot at 20 MiB, 100,000 rows and one million cells. Views, virtual tables,
generated columns and BLOBs are rejected. SQLite can use or create its normal
shared-memory file; the database is opened read-only. Row ordering is unspecified.

### Large scheduled CSV or TSV inputs

Opt in to **Allow large scheduled CSV/TSV inputs** for one local file or folder.
Only trim, rename, drop-column and delete-row steps are accepted; joins, branches,
quality rules and other transformations are rejected. Input and output byte
budgets and the separate Windows worker's memory limit are calculated from
currently available memory, commit space and vault storage; there are no fixed
100 MiB input, 20 MiB output or 256 MiB worker ceilings. These checks are
estimates, are rechecked before inputs are read and before worker execution,
and do not reserve resources.
Inputs remain limited to 100,000 rows, 200 columns, one million cells and 1 MiB
of UTF-8 headers; the normal CSV field-size limit still applies. Large-mode
folder scans use the same current resource budget rather than the standard
200 MiB cumulative scan ceiling. A 512 MiB vault free-space reserve remains.
The app must remain open and signed in for scheduled checks; originals are not
modified.

Use synthetic input exceeding the former 100 MiB size and a suitable approved
workflow producing output larger than the former 20 MiB ceiling. Verify both
complete successfully on a sufficiently provisioned test device, and verify
that constrained memory or storage produces a clear resource-budget rejection.
Other formats and workflows retain their normal limits.

### Folder inputs and retention

1. Make a separate local test folder and copy `orders.csv` into it. Upload and
   match `orders.csv` as the sample above the schedule form. Select **Scan a
   local folder**, choose that folder, and verify its volume and folder ID.
2. Set a first run a few minutes ahead and confirm the schedule. Keep the app
   open and signed in. Existing files are included. Wait at least 60 seconds
   after writing the test file and observe one completed run and then a
   **no_changes** result. Modify the file, wait for the next due check and
   verify a new whole-file run. The original remains untouched; selected
   filenames are recorded in the encrypted run history.
3. For a saved join, choose folders for the main and join inputs and upload
   matching samples above the form. Use the same filename stem, such as
   `batch.csv` in both folders. Changing the join file produces another run.
   Missing or duplicate stems pause the schedule. Subfolders are not scanned.
4. Open **Review retention cleanup**, select an age or a newest-item count,
   and preview candidates. Runs and input snapshots are counted separately.
   Confirm deletion individually only for synthetic items you no longer need.
   Referenced items and recent reviews may be protected. Snapshot discovery
   only covers files tagged by this source revision; no automatic deletion is
   performed. Review retention before removing the schedule: its retention
   review will no longer be available after removal.

To test fairer checks, make a folder schedule and a separate vault-input
schedule due together. A folder backlog should not keep the other due
schedule from receiving a check. In a separate test, place a recently changed
file before a stable file alphabetically; the stable file should run while the
other waits. Missing or ambiguous join matches can still pause the schedule,
and the 200 MiB scan limit still applies to standard folder scans. Large-mode
folder scans instead use the current device resource budget.

The 60-second settling time cannot guarantee a producer has finished writing.
Folder changes are observed only at checks; a file removed and restored
unchanged between checks may not be detected.
After an interruption or a failed folder input, inspect the displayed input,
run history and any destination before choosing **Mark input processed** or
**Retry input after review**. Retrying may duplicate a completed run or
delivery; marking processed can skip an unfinished run. Resume separately.
Copies outside the app and filesystem remnants are not erased.

New folder runs can recover automatically if interrupted before execution
begins, or if a completed vault-only run has a readable output matching its
recorded digest. Delivery schedules, change-report schedules interrupted after
execution starts, and other uncertain cases still pause for review. A folder
schedule with change reports requires retry after review rather than marking
the input processed. Older run records without a digest also require review.

To test automatic change reports, create a non-branched schedule and choose a
unique, nonempty output key. Run a synthetic file, then alter, add and remove
keyed rows and run it again. Check the added, changed, removed and unchanged
counts in history and verify the full output. Duplicate keys, changed output
columns, or exceeding 200 inputs or 10,000 total baseline rows pause the
schedule before delivery. The report compares cell text values, not workbook
formatting or metadata, and does not support formula cells in the selected
output sheet. The baseline advances when the report succeeds, even if later
delivery fails. Removing an entire input file does not create a deletion
report. The **Operations overview** sits between **Workflow reminders** and
**Automatic workflow schedules**, and is also reachable from section navigation.
Check its summary metrics and filter by due checks, upcoming checks within
seven days, or schedules needing attention; upcoming excludes checks already due.
Use **View schedule and actions** to jump to the matching schedule. With no
schedules it shows an empty state; loading and load errors are identified
separately. The overview summarizes checks and warnings, not the number of files
waiting in folders. A completed
scheduled run with a warning-level quality finding appears in the attention
view; open the schedule and run history to inspect it.

Open **Evidence report** on a history item to preview its saved run metadata.
You can explicitly save an unencrypted HTML, JSON or Markdown report. Reports
omit row data but can contain sensitive filenames, column names and quality
details. The report is not a signature or proof of delivery.

## 10. Archive or permanently delete a version

1. In **Workflows**, select the version. Open **Archive or restore this
   version**, check the confirmation box and click **Archive this version**.
   Archived versions are hidden from the dropdown by default.
2. To restore or delete one, check **Show archived versions** above the
   **Workflow** dropdown and select the archived version.
3. To delete it permanently, open **Archive or restore this version**, check
   **I understand this version will be permanently deleted**, click
   **Permanently delete this version**, and confirm the dialog.
4. If deletion is blocked, remove that version's reminders and automatic
   schedules first. If it is the last version in the family, delete its
   **Synthetic workflow test cases** first. Then try again.

Deletion removes only the selected version; other versions, run history,
outputs, uploads, downloads and backups remain. Other workflows may retain
saved snapshots of its cleaning steps in joins. Shared test cases remain when
other family versions exist. Archived versions can be restored before
deletion, but a deleted version cannot be restored through the app.

## Troubleshooting

- **A button is missing or disabled:** select an approved version, upload the
  needed file, complete mappings and worksheet selection, and check any
  required confirmation box. Editing options generally appear only for
  approved versions; newly saved versions are drafts.
- **A workflow is absent:** sign in to the same account used to create it.
  Archived versions need restoring before use.
- **Inspect failed: 400:** the current Source toast displays only the status;
  it does not identify the cause. The workbook may have an unsupported feature
  or selected-sheet headers. Check that the installer includes the latest fix,
  retry a simple synthetic workbook, and keep the original file unchanged.
- **XLSX still fails:** select a sheet with unique, non-empty text headers in
  row 1. Check for unsupported rich text, shared/array formulas, error cells,
  defined names, drawings or other workbook features. Do not assume header
  changes alone resolve every 400 error.
- **The right join key must be unique:** choose a second input with nonempty,
  unique keys. Repeated SKU rows on both sides are not a supported
  many-to-many workflow join; a unique catalog lookup can be the right input.
- **No automatic run:** confirm the app is open and signed in, the time is due,
  the schedule is active, and the inputs remain available. Read **Last result**
  and history before retrying.
