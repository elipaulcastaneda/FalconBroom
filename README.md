# FalconBroom — Data Preparation Automation for Business Professionals

FalconBroom is a data preparation automation application designed for non-technical business professionals who need to clean, combine, transform and prepare data without building complex data pipelines or writing extensive code. It aims to reduce time spent on repetitive spreadsheet cleanup, inconsistent data formatting, data wrangling and preparation for business reporting and analysis.

**Status:** Pre-release Windows desktop beta for personal or internal business evaluation. The public repository is available under a proprietary [beta software license](LICENSE), not an open-source license.

[Official website](https://falconbroom.com/) · [Download the Windows beta](https://github.com/elipaulcastaneda/FalconBroom/releases) · [Installation guide](docs/installation.md)

## Who is FalconBroom for?

- Individual non-data business professionals, regardless of employer size
- Operations and administrative teams
- Finance and accounting professionals
- Sales and marketing teams
- Business analysts who frequently prepare spreadsheets and CSV data
- Small and midsize businesses, particularly organizations with 20–500 employees

## What can FalconBroom do?

The project is designed to support the following data preparation workflows:

- Profile datasets and identify data quality issues.
- Suggest data cleaning and transformation operations.
- Interpret natural-language data preparation instructions.
- Preview transformations before applying them.
- Combine data from multiple sources.
- Create reusable transformation recipes for repeatable workflows.
- Export prepared data for downstream reporting and analysis.

These describe the project's capabilities and intended workflows; the downloadable beta may differ from the current source branch. Consult the [published release](https://github.com/elipaulcastaneda/FalconBroom/releases) for available builds. Not every source connector or security feature documented in this repository is necessarily available in that installer.

## Getting started

1. Download the Windows beta installer from [GitHub Releases](https://github.com/elipaulcastaneda/FalconBroom/releases).
2. Read the [installation guide](docs/installation.md) and beta limitations before evaluating the app.
3. Try a synthetic dataset, such as [sample customer data](samples/demo/customers.csv). Keep a backup of the original.
4. In the app, use the Source tab to upload data, suggest or specify preparation steps, preview the results, and apply the recipe when satisfied. For XLSX uploads, select a worksheet when prompted; the Source preview shows its headers and rows rather than cell-extraction metadata. Review the output before relying on it.

## Documentation

| Guide | Description |
| --- | --- |
| [Installation](docs/installation.md) | Windows beta download and evaluation guidance |
r| [Workflow testing](docs/workflow-testing.md) | Step-by-step desktop workflow tests and button locations |
| [Prompt guide](docs/prompt-guide.md) | Natural-language instructions and examples |
| [Supported sources](docs/supported-sources.md) | File uploads and backend source connectors |
| [Development](docs/development.md) | Architecture, backend and frontend setup, local development |
| [API reference](docs/api-reference.md) | Existing API examples and interactive API documentation |
| [Building](docs/building.md) | Packaging notes and installer build guidance |
| [Security](docs/security.md) | Current-source security notes, limitations and release checks |

## Beta limitations and privacy

Use synthetic or non-sensitive data during evaluation. The software is pre-release and may contain bugs or lose data; keep backups and verify outputs. Online authentication and optional remote services may be involved. Do not assume that all data stays local, that the beta is suitable for regulated or sensitive information, or that features described on the main branch are already available in a published installer.

See the [test-data policy](PRIVACY.md), [draft customer privacy notice](docs/customer-privacy-notice-draft.md), and [security notes](docs/security.md) for details. The draft notice is not a finalized customer privacy policy.

## License

<<<<<<< HEAD
Source connector support
- The API accepts local files, `file://` URIs, `http://` and `https://` downloads, `s3://bucket/key` objects, and warehouse-style URIs for SQLite or DuckDB.
- Warehouse URIs materialize query results to a cached CSV before profiling or previewing them, for example `sqlite:///data/demo/sample.db?table=people` or `duckdb:///data/demo/sample.duckdb?query=SELECT%20*%20FROM%20people`.
- Use `POST /resolve-source` to inspect how a source was resolved and where the materialized file lives.

Example quick test:
1. Start backend:

```bash
python -m uvicorn fbroom.main:app --reload --port 3009
```

Alternative runner and helper scripts

If running via the `uvicorn` CLI fails to bind on your machine, use the programmatic entrypoint added for development (it respects the `PORT` environment variable). The repo also includes two helper PowerShell scripts under `scripts/`:

- `scripts/run_dev.ps1` — runs the backend in development mode (hot reload) on port `3009` (dev-only features).
- `scripts/run_prod.ps1` — runs the backend in production-like mode (programmatic runner) on port `3010`.

Usage (PowerShell):

```powershell
# Development (dev-only features, hot reload)
.\scripts\run_dev.ps1

# Production-like (no reload, programmatic runner)
.\scripts\run_prod.ps1
```

If the default dev port `3009` is already in use on your system, change the `PORT` env var in the script or pass a different port explicitly (for example `3010`).

Running the packaged Tauri app against a specific backend port

When launching the packaged native app you can point it at a backend running on a non-default port by setting the `FALCONBROOM_BACKEND_URL` environment variable before starting the native executable. Example (PowerShell):

```powershell
$env:FALCONBROOM_BACKEND_URL='http://127.0.0.1:3010'
$env:RUST_LOG='debug'
.\src-tauri\target\release\falconbroom-tauri.exe 2>&1 | Tee-Object tauri_run.log
```

This is useful when `3009` is unavailable or you prefer to run the backend on a different port for testing.

2. Start frontend (in another terminal):

```bash
cd frontend
npm install
npm run dev
```

3. Open the Vite UI at `http://127.0.0.1:5174` (or run the Tauri app which points to that dev path). Use the file picker or enter `data/demo/customers.csv`, click `Suggest` to populate the recipe editor, then `Preview` and `Apply`.

Running the packaged Tauri app (native)
--------------------------------------

Prerequisites:
- Rust toolchain (`rustup` + `cargo`) installed
- Node.js + npm installed
- Python 3.11 recommended (install from https://python.org). Newer Python versions such as 3.14 may not yet have prebuilt wheels for some native dependencies used by this project (e.g., `duckdb`, `polars`). The build and packaging scripts assume Python 3.11 or a compatible system Python is available in PATH.

Note: if you already have Python 3.11 installed you can create a venv and install dependencies:

Windows (PowerShell):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

macOS / Linux:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

To run the Tauri app in dev mode (it will spawn the Python backend automatically):

```powershell
# from repo root
cd frontend
npm install
npm run build   # build the frontend assets

# run the Tauri app from the correct project folder
cd ..\src-tauri
cargo tauri dev
```

Or from `frontend`, use the helper script:

```powershell
npm run tauri:dev
```

Notes:
- In Workflows, use the section links to reach the run, review, history, reminder and automatic-schedule areas. After selecting a version, open **Inspect steps, joins, branches and editing options** to review its configuration or create a new draft; **Synthetic workflow test cases** is directly below it. Approve a reviewed draft before running it. Upload and match a file, then choose **Validate and review**; the review appears next, with **Confirm and run**. Find output downloads and comparisons under **Workflow run history and export**. Join inputs are configured during column matching.
- Archived workflow versions are hidden unless **Show archived versions** is selected. An archived version can be permanently deleted after confirmation, once its reminders and automatic schedules are removed; the last version also requires deleting shared synthetic test cases first. Other versions, saved join snapshots, run history, outputs, uploads and external copies remain.
- In run history, delete an individual completed, failed or blocked run and its vault output together after confirmation. Started or interrupted runs cannot be deleted; an incomplete failed-run bundle must first be reviewed and removed using interrupted-file cleanup. Deletion affects future comparison baselines and leaves schedule results, other runs' comparisons, downloads, delivered files, backups and filesystem remnants intact. It is not secure erasure. A minimal protected used-review marker remains to prevent a reviewed run from being replayed.
- The local account-isolated Windows desktop includes a first version of **Workflows**. In Source, save a supported recipe as a named draft, or upload a CSV, TSV or supported XLSX file and choose **Save blank workflow** to start with its columns and no cleaning steps. Review and approve the draft in Workflows; quality rules, transformations, joins and branches can then be added in new draft versions. A blank workflow passes mapped input values through before any later operations. For a manual run, upload a UTF-8 CSV or TSV, flat JSON, supported Parquet or supported XLSX, match columns, review the full-input checks and sample, and confirm the run. New versions retain earlier versions. Non-XLSX workflows support normalization, deduplication, renaming and dropping columns, and produce CSV output. Values are treated as text and their accuracy is not automatically checked; input is limited to 20 MiB, 100,000 rows and 200 columns. Review expires after ten minutes and changing an input requires another review. A started run without confirmed completion may have been interrupted; inspect history before retrying. Workflow definitions, inputs, outputs and history use the account-scoped desktop vault; ordinary downloads are plaintext, with optional encrypted ZIP downloads. Spreadsheet programs may interpret CSV values beginning with `=`, `+`, `-` or `@` as formulas.
- Approved workflow versions can carry data-quality rules (non-empty, unique, allowed values, numeric range, date format and range, minimum or maximum rows). Dates use an explicitly chosen `YYYY-MM-DD`, `MM/DD/YYYY`, or `DD/MM/YYYY` format; real XLSX date cells are also accepted. Column rules can allow a chosen percentage of failures: the rule fails only when the rate exceeds the threshold. Empty values are excluded from the denominator except for non-empty rules; skipped and uncalculated formulas are excluded. Existing rules skip formulas; a new rule can instead check results from the bounded local calculator and skip, warn or block when a formula cannot be calculated. Original workbook caches are not trusted. Numeric formula results are not converted to dates. Rules run on the final output at review and again at run time; "block" rules stop a run before any output is created and record a `blocked` history entry unless you review again and explicitly choose to run anyway (recorded in history), while "warn" rules are recorded. Findings contain counts and row numbers only, never cell values. Column matching suggestions must be accepted or dismissed by you and are never applied automatically. Reviews and history compare row counts, columns and quality results with the previous completed run of the same workflow family; runs completed before this feature have no column history. All checks are local.
- Transformations can be added to an approved workflow as a new draft version: keep or remove rows by condition, replace values, split or merge columns, calculate a new column (add, subtract, multiply, divide with exact decimals), group and summarize, and pivot. Source recipes using literal `replace` are also supported: they replace the first occurrence in each non-null text cell, case-sensitively; workflow CSV inputs treat blank fields as empty text. The workflow editor's `replace_values` offers whole-cell or all-occurrences matching separately. They apply to CSV, TSV, JSON and Parquet inputs (not XLSX) and produce CSV output. In a workflow with saved joins, a step can run before the joins or on the joined result. A pivot must be the last step and cannot precede joins; its columns come from the data, so quality rules can reference only its row columns. Suggestions inspect sampled cell values locally, report counts and column names rather than cell values, and are applied only when you click Add. Depending on the data, they can suggest combining text columns, replacing exactly empty values with the literal label `Unknown`, or adding numeric columns; decide whether each operation is appropriate.
- Workflows also accept supported Source `regex_replace`, `map`, `cast`, `impute` and `conditional` steps, or one of these steps entered in the advanced JSON editor. These use textual comparisons and may differ from Source's immediate execution; review the displayed settings, full-input checks and sample before running. Regex uses the Polars/Rust engine with bounded patterns, flags and output; unsupported syntax such as lookaround is rejected. Mapping is exact and case-sensitive. Casts stop on invalid values rather than coercing them; numeric magnitudes and precision are bounded, integer casts reject fractions, and date casts support ISO input or the explicit formats `%Y-%m-%d`, `%m/%d/%Y`, `%d/%m/%Y` and `%Y-%m-%d %H:%M:%S`. Blank or whitespace-only cast values are unchanged.
- These five actions also work on the selected main sheet of supported XLSX workbooks. Unchanged cells retain their types, and supported formatting, formulas, merged cells and simple tables are preserved. An action fails if its target or any column it reads contains a formula, or if it would change a non-anchor merged cell; unrelated formulas are retained and processed by the existing bounded calculator. Changed text is stored as text even when it begins with `=`, preventing formula creation. Numeric and boolean casts, numeric imputation, and safely representable numeric or boolean assignments use native Excel cells; date casts use native ISO date cells. Excel numbers are limited to 15 significant digits: casts and explicit values exceeding this precision are rejected, while computed mean, median, row-mean and regression results are rounded to 15 significant digits. Timezone-aware dates and sub-millisecond times cannot be written. Existing cell styles are retained, so check date and number display formats in spreadsheet software. XLSX workbook limits and existing restrictions on structural edits, tables, merged cells and unsupported workbook features still apply.
- Imputation treats empty strings and explicitly configured `treat_as_missing` markers as missing (not whitespace unless configured). Supported strategies include constants, mean, median, mode, forward/backward fill, copying another column, row means and linear regression. Aggregate and regression strategies can group by one column, including a separate blank-key group. Mode ties use the lexicographically smallest text value. Forward/backward fill can leave leading/trailing gaps; copying a missing source can leave a gap. Empty training groups and missing regression predictors fail. Linear regression uses floating-point arithmetic, rejects ill-conditioned data and is limited to 20 predictors, 256 groups and one million predictor cells; ridge regression is not supported. Other operations also have output and numeric bounds.
- Conditional assignments support exact/in-list text comparisons, bounded numeric comparisons and nested `and`/`or`/`not`; `contains` uses a regex, not literal matching. Blank numeric values do not match, but other nonnumeric values stop execution. Source-generated `if ... then set column to value` assignments are accepted when unambiguous. Other conditional actions and expanded conditional steps are rejected rather than silently ignored or applied twice. Source's natural-language parser can interpret complex expressions differently from the wording: check the displayed parsed condition and sample, especially parentheses. Approval and the usual per-run review and confirmation remain required; explicitly authorized schedules retain their existing safeguards.
- XLSX workflows select a main worksheet and can save structural edits for up to 10 additional named worksheets in an approved version. Each additional sheet needs the expected headers; edits run in saved order after the main sheet and are previewed separately. Text, numbers, dates/times, booleans and empty cells are retained with their types; normalization accepts text and empty cells only. Plain shared strings are converted to inline strings across sheets, removing the original shared-string table so unused old strings are not retained there. Ordinary formulas are retained. A bounded local calculator caches results for a conservative subset: integer literals and cell references, `+`, `-`, `*`, exact integer division and `SUM`, `MIN`, `MAX`, and exact integer `AVERAGE` with supported arguments and ranges. It does not evaluate formulas using the network. Fractional values, unsupported functions, errors, cycles, excessive calculations and integers beyond 15 digits remain uncalculated with no cached result. The review shows calculation counts, up to 20 uncalculated cell locations and calculated values in the sample; spreadsheet recalculation is requested but may not occur. Verify results in compatible spreadsheet software. Formula expressions may contact external services or have other effects when opened; review them before opening an output. Merged cells and simple Excel tables are preserved for nonstructural edits; structural edits on their sheet and changes to table headers are rejected. Tables with totals, filter criteria, calculated columns or external connections remain unsupported. Shared or array formulas, error cells, rich text, defined names, drawings and other unsupported features are rejected. The workbook is limited to 20 MiB compressed, 64 MiB expanded and one million cells per selected sheet. Supported cell formatting is retained. Workbook metadata and unmodified workbook parts are retained; they are not sanitized. Unsupported workbooks are rejected rather than silently converted.
- Supported XLSX worksheets may contain Excel's ignorable row-descent and worksheet revision-ID metadata. Other unsupported worksheet extensions remain rejected.
- An approved workflow can be extended in Workflows with a new draft edit: delete a row by number, delete rows matching an exact value, delete a column by name, or insert a blank row or a blank column with a unique header. Positions refer to the current result after earlier steps; row 1 is the header and cannot be deleted. A missing row position is an error. Inserted workbook cells use default formatting. Structural edits affect the selected sheet, including in multi-sheet workbooks; supported references to that sheet are adjusted in edit order across the workbook. Unsupported functions or references, references to deleted cells and references shifted outside worksheet limits are rejected rather than guessed. Structural edits reject frozen or split panes on the selected sheet, and column edits reject its custom column formatting. Review every run, since positions and matching rows can change between files.
- Each quality rule can instead target a user-selected additional XLSX worksheet, including one without edits. Additional-sheet rules check the workbook after sheet edits and before joins; main-output rules still check the final joined result. Missing sheets or non-XLSX inputs are rejected. Formula handling follows the rule's chosen policy, findings identify the sheet and contain no cell values, and blocking rules require an explicit manual override (automatic schedules never override). At most 50 rules across 10 additional sheets can be saved. An additional worksheet's before preview reflects edits already performed on earlier worksheets in that run.
- Optional local input comparisons use the first 20,000 rows for value-free type counts, distinct/duplicate counts, distribution and numeric-range change indicators. An optional user-selected unique, nonempty key compares all rows in the mapped workflow columns and reports added, removed, changed and unchanged counts only; formulas in those columns prevent keyed comparison. The comparisons are informational and never alter mappings or block runs.
- An optional ordered chain can join CSV, TSV, JSON, Parquet and selected supported XLSX sheets using explicit keys and left or inner joins; output is CSV and does not retain workbook formatting or formulas. JSON must be a nonempty array of flat records with the same fields; Parquet requires supported flat scalar types and is limited to one million cells and 64 MiB of expanded column data. Selected XLSX sheets containing formula cells are rejected. XLSX, JSON and Parquet values are converted to text: empty or null values become empty strings, booleans `true` or `false`, dates/times ISO format, and numbers their textual representation. Comparisons are exact text; empty left keys never match, and each added file's keys must be nonempty and unique. Added columns use `right.`, `right2.`, and subsequent prefixes; each result is limited to 20 MiB and 200 columns. There is no fixed join count, but processing is limited to 400 MiB of cumulative input and intermediate output plus 4 KiB per input, and ten million cumulative input and intermediate cells. All inputs and sheet selections are bound to review and inputs checked again before execution. Join settings can be saved as a new draft workflow version, approved, and reused with new inputs; expected columns are checked for each added file. This is not general Source/Joins orchestration.
- Each additional join input can optionally use a snapshot of an approved single-input workflow's cleaning steps before joining. Its expected input headers must match, and review shows the cleaned input sample. The snapshot only changes when the user saves and approves a new join version. Input workflows with quality rules, pivots, additional worksheets, branches or joins cannot be used this way.
- Use the visual branch editor or advanced JSON editor on an approved workflow to save a branching graph as a new draft. Nodes run in order and may transform or join earlier stages. `main` is the cleaned main input, `input2` and later are cleaned saved join inputs, `join1` and later are intermediate join results, and `result` is the final sequential result. Outputs give a unique name, a stage and optional quality rules; their CSV previews and findings are reviewed before running. Named outputs are stored together in an encrypted vault bundle and can be individually downloaded, optionally as encrypted ZIPs. Branches do not support pivots; XLSX branch input sheets cannot contain formulas and output is CSV without workbook formatting. The combined main, worksheet and output rule limit is 50. Tests require a synthetic expected CSV for each named output. Review and history compare named output row counts and columns when the immediately preceding completed run also has named outputs; detailed value comparisons can also compare a selected named output in two runs.
- Synthetic workflow test cases are optional and shared across versions of a workflow family in the account-scoped encrypted desktop vault. Choose synthetic input files, an expected output, optional main-column mapping, and whether a quality stop is expected; then explicitly run a case against a draft or approved version. A test does not approve a version, create an output file or add run history. Output columns, row order and values must match; quality findings and differing cell locations are shown without the differing values. For XLSX without joins, sheet names and order and the values, types and formula expressions in the main and edited sheets are compared, but formatting, other sheets' contents and formula caches are not. Inputs support CSV, TSV, JSON, Parquet and XLSX; expected output is CSV except for XLSX inputs without joins, which require XLSX. Limits are 512 KiB per file, 2 MiB and 20,000 cells across selected tables (including edited sheets), 50 files per case and 50 cases per family. A case may fail on a version whose inputs or processing requirements have changed.
- Workflows can save encrypted, account-scoped daily, 7-day or 30-day reminders for a chosen local folder or a previously uploaded vault file. Reminders appear inside the app while signed in; an overdue reminder persists until acknowledged. For a folder, the user selects a file when reviewing the reminder: FalconBroom does not monitor or read the folder automatically. Vault inputs must still be matched and reviewed. Reminders do not run work automatically. Acknowledging a reminder skips missed occurrences without asserting that a run completed. Intervals use fixed 24-hour days and may shift in local time across daylight saving changes.
- Separately, users can explicitly authorize automatic schedules for an approved workflow version, including its saved joins. Select an existing protected upload or an exact local file for each input, the current column mappings, optional worksheet names, a first time and a daily, 7-day or 30-day interval. These schedules run only while the desktop app is open and signed in; checks occur roughly once a minute, one schedule per check. A started run may finish after sign-out. Missed occurrences run once, then return to the original cadence; intervals use fixed 24-hour days. The app validates the chosen files and captures their column names at setup. Changed column names or order, unavailable inputs, unapproved versions, blocking quality rules or other failures pause the schedule; warnings remain informational. Extra input columns require explicit permission. Schedules can be paused, resumed or removed, and interrupted runs pause for history review rather than automatically retrying. Review history before resuming an interrupted run to avoid duplicates. Successfully read local inputs are retained in the encrypted vault on each attempt; outputs and run history are also encrypted there. Optionally authorize a plaintext copy or AES-256 encrypted ZIP in an explicitly chosen local folder. ZIP passphrases are session-only by default and must then be re-entered after sign-out or restart. You may instead opt in per schedule to remember the passphrase in its encrypted account-scoped vault record on this device, and may replace or forget it later. The Windows-user-protected vault does not protect it from malware or someone controlling that Windows account. Removing a schedule removes its remembered passphrase but does not erase backups. A session passphrase takes precedence over a remembered one. A due schedule pauses before running if its passphrase is unavailable. Re-entering a different passphrase changes the password for future ZIPs, not existing ones. ZIP filenames and entry names are visible; keep strong passphrases separately. The delivered file, including ZIP overhead, is limited to 20 MiB. Filenames use the run ID, existing files are not overwritten, and a delivery failure pauses the schedule without deleting its vault output. Synced folders may disclose plaintext copies. Automatic schedules never accept quality-rule overrides or apply matching suggestions.
- For a branched schedule, explicitly choose the named outputs to deliver; they are placed together in one plaintext or AES-256 ZIP. Scheduled local delivery verifies the chosen folder's volume and file ID when authorized and again before running and publishing. It opens each folder component without following reparse points, holds directory handles against renaming, and publishes relative to the verified folder handle without overwriting existing files. Filesystems that cannot provide the required identity and handle-relative operations are rejected. Existing schedules without a recorded folder identity pause until you choose and authorize a folder, then resume them explicitly. A changed or unavailable folder also pauses the schedule. A file ID can be reused after deletion and is not permanent proof of identity across restarts or volume replacement. These protections do not defend against an administrator or malware running as the same user. An interruption can leave a temporary file in the selected folder, including plaintext if an unencrypted copy was selected; review and remove any `.falconbroom-*.tmp` files yourself after an interruption. Interrupted branched runs can also leave an inaccessible encrypted bundle in the vault.
- Automatic schedules may instead use selected weekdays or a monthly day (including the last day), at a local time in a named IANA time zone. Preview the next five occurrences before authorizing. Dates missing from a month and nonexistent daylight-saving times are skipped; repeated daylight-saving times occur once, at the first occurrence. As with fixed intervals, missed occurrences are caught up once. Time-zone rules come from the system or bundled time-zone data and may change with updates; review schedules when rules change. The app must remain open and signed in for checks.
- An automatic schedule can instead scan explicitly selected local input folders, using an uploaded sample per folder to establish columns, even when the folder is empty. A folder join requires a main input folder; matching uses the case-insensitive filename stem, ignoring extensions, and every main file needs one unambiguous matching file in each folder join. Existing main files are included at the first check. Each new or changed matched set, including a changed join or fixed input, runs separately; deleted files are not processed. Subfolders and unsupported extensions are ignored. Each folder may contain at most 1,000 supported files, each file is limited to 20 MiB, and a scan is limited to 200 MiB of folder inputs. Files modified within the preceding 60 seconds wait for another check. This is only a settling heuristic, not proof another program has finished writing; use atomic file publication when possible. Folder identity is checked with Windows handles, and replacement or redirection pauses the schedule. Recreate the schedule to authorize a replacement input folder. Originals are never modified or deleted. Encrypted snapshots are retained even after a failed attempt.
- Folder progress is stored encrypted per account. A due schedule handles at most one changed set per check until no changes remain, then advances its next due time. Duplicate processing cannot be ruled out after an interruption: inspect the recorded input, run history and destination, then explicitly mark it processed or choose to retry before resuming. Marking processed can skip an unfinished run; retrying can duplicate a completed run or delivery. Quality, schema, matching, delivery and other failures pause for review. Each set uses whole-file snapshots, not incremental rows, and separate outputs are not automatically merged.
- Each automatic schedule offers review-only retention by age or by keeping the newest count; runs and encrypted input snapshots are counted separately. Preview candidates and individually confirm each deletion. Completed runs and outputs are considered; snapshots are considered only when tagged by this version, not older untracked snapshots. Saved references, recent workflow review tokens, active or unresolved input sets and redirected files block deletion, with references checked again before removal. In-memory selections and copies outside the app are not tracked; refresh any open views after cleanup. Originals, deliveries and backups are not deleted, used-review markers remain, and deletion is not secure erasure. No cleanup runs automatically.
- New automatic schedules with saved joins can optionally warn when a join has unmatched rows. The warning remains on the schedule until a later run has no unmatched rows; it does not stop the run or delivery. Counts are summed across join stages rather than unique source rows. This is not a comprehensive referential-integrity check.
- Optional freshness alerts check a local file's modification time or the newest supported file in a folder against a user-selected threshold; empty, unavailable and future-dated sources also alert. They do not monitor vault inputs or prove data completeness. Checks run only while the app is open and signed in, and process one monitored schedule per idle check; due work takes priority, so alerts may be delayed. Paused schedules are not checked.
- Windows notifications may be enabled separately for each schedule. A generic message is sent for freshness warnings, relationship warnings and schedules that pause; it contains no workflow name, path or row data. Windows can retain notifications after sign-out, and operating-system notification settings can prevent display. The app also shows warnings in-app.
- New folder runs record an output digest and can recover automatically after an interruption only when execution had not begun or a completed vault-only run and its output digest are verified. Delivery schedules and other uncertain cases still pause for review. Existing runs without a digest cannot use completion-based recovery. Run history can preview an evidence report and export HTML, JSON or Markdown after confirmation; exports are unencrypted and can contain sensitive metadata, and are not signatures or proof of delivery.
  Online account verification must succeed. While paused, a due occurrence can be skipped before resuming.
- Optional input profiling compares the first 20,000 rows of the current file with a user-selected baseline, using the chosen column mappings. It reports empty, numeric, text and formula counts without copying cell values; it never changes the mapping or blocks a run. Optional run comparison uses a user-selected unique nonempty key and columns in two completed runs of the same workflow family. It reports added, removed and changed row counts; changed values are shown only on request, up to 20 keys, and are not saved to run history. The key and selected columns must exist in both outputs and cannot contain formulas.
- From run history, a user can choose a local fixed or removable folder and explicitly save an unencrypted CSV or XLSX copy (up to 20 MiB) named with the run ID. Confirm the selected folder and its identity before saving. This uses the same handle-based folder verification and no-overwrite publication as scheduled delivery; redirected folders and unsupported filesystems are rejected. A crash or cleanup failure can leave a temporary plaintext file in the folder. Local folders may be synced by other software. This is a manual action, not scheduled or external delivery. Encrypted ZIP download remains a separate option.
- Run history can inspect and, after individual confirmation, remove recorded interrupted local-delivery temporary files and incomplete encrypted bundles for unfinished runs. Folder and file identities are rechecked with Windows handles; active or changed files are not removed. Only delivery attempts recorded by this version are discoverable; older unrecorded temporary files still require manual inspection. This does not guarantee secure erasure or defend against software controlling the same Windows account.
- The Windows desktop Settings tab provides individual optional remote-service choices. Existing behavior is preserved by default. Local Source and Joins operations continue to work when optional integrations are disabled; remote lookup or Drive-dependent operations report that the service is disabled. Supabase authentication remains online. The configured remote backend requires HTTPS and is blocked if any optional-service choice is disabled; restart to switch backends. Saving waits for coordinated desktop requests and optional-service calls, but cannot stop work already accepted by a remote server. Arbitrary HTTP lookup and audit-export destinations can contact other services independently; independently started workers, cloud-synced folders and other applications are outside these controls.
- With the local Windows desktop backend, Source and Joins offer optional password-protected AES-256 ZIP downloads; ordinary downloads remain unchanged. The archive requires a compatible tool such as 7-Zip, and its member name and size remain visible. Use a long randomly generated passphrase and keep it safe; there is no password recovery. A strong passphrase matters particularly because the interoperable ZIP encryption format uses a relatively inexpensive password derivation. Encrypted downloads do not protect extracted files, existing copies, processing temporary files, or remote-server data. This option is recommended for financial, healthcare and personal information after the app's safeguards are assessed; the beta still recommends synthetic or non-sensitive data.
- The packaged app starts the bundled backend on loopback with a per-launch session secret. Keep this backend private; the session secret is not a defense against all software running under the same OS user.
- In this source revision, the local desktop backend verifies the account online and separates new uploads, recipes, outputs, inspections, runs, snapshots, checkpoints, drafts and upload-history entries by account and trusted Supabase project on this device. Supabase verifies identity; workflow data stays on the device. Existing shared workspace and browser records are not automatically assigned or imported. An older installer does not include this change.
- Team and shared-upload features are unavailable in the account-isolated local desktop backend.
- Account isolation does not protect against software or another person with access to the same Windows user profile and its vault keys. Use separate Windows profiles where that boundary is needed.
- Settings provides a separately confirmed local-workspace cleanup for all accounts on the device. It removes uploads, outputs, recipes, inspections, history and snapshots, and abandoned lock-protected temporary workspaces. Active workspaces, older untracked temporary files, consent records, downloaded exports, backups and files elsewhere are not removed.
- On Windows, desktop cleanup requests wait for participating sidecar HTTP requests and startup migration to finish; new requests wait while cleanup runs. Desktop consent export and deletion jobs normally run within their initiating request; independently started consent workers running this version also use the request gate. If coordination times out, cleanup does not start. This does not coordinate older workers, other external programs or other devices.
- Automated Supabase account and cloud-data deletion is coming soon and is not available in the beta desktop app. Users can email the contact in the draft privacy notice, and the maintainer will promptly process Supabase account and cloud-data deletion requests manually, as soon as reasonably possible, after verifying identity. Do not bundle a Supabase service-role key; a trusted server-side deletion service and an end-to-end release test are still required.
- Desktop sign-in credentials use the Windows credential store when available and otherwise remain in memory for the session. Updating may sign out existing users. A storage warning means previously saved credentials may need manual removal.
- Windows desktop uploads, normalized uploads, conversion metadata, recipes, history, snapshots, and outputs from the integrated apply, patch, join, rollback and parquet routes use chunked AES-GCM. A random master key is protected by Windows DPAPI for the current user profile. The account-isolated desktop does not automatically migrate or assign legacy shared workspace files, including `output_from_text.csv`; preserve them for manual review. The unreleased `FBVAULT1` prototype format is not supported; retain a backup before trying this revision.
- In this source revision, a missing or unopenable desktop vault key blocks workspace access. Startup offers a separately confirmed fresh profile that leaves existing profiles in place, or import of a matching recovery file. Close older app versions and workers first and restart afterwards. Use Settings to select a preserved profile. Existing shared or account data is not automatically moved into the fresh profile.
- Settings can export the current profile's master key as an authenticated, passphrase-encrypted recovery file (scrypt and AES-256-GCM). Save it outside FalconBroom app data and retain a long random passphrase separately. The recovery file contains **only the master key**, not the encrypted data: back up the data separately, and test recovery using copies. Recovery verifies the key against encrypted record headers and the audit chain before installing it; it does not verify every file's contents. A wrong passphrase, different key or unreadable verification data stops recovery. If no verifiable vault records remain, recovery cannot confirm a match. Inspection records protected directly with DPAPI may still require the original Windows profile.
- This revision's uninstaller warns that **Delete app data** deletes the keys and files. Before allowing deletion it checks that each profile with a usable vault key has an unchanged recovery export outside app data; it refuses deletion if a key is missing or an export cannot be verified. The check cannot prove the passphrase is retained or that encrypted-data backups exist. Close all FalconBroom versions and workers and do not reopen them during uninstall. Older uninstallers do not provide this protection. Recovery files cannot be created retroactively for a key already lost.
- Managed Source and Joins CSV outputs use a bounded in-memory buffer where possible; larger CSVs and other supported output formats use lock-protected temporary workspaces before vault encryption. Rollback, patch and Parquet outputs also use these workspaces. This reduces plaintext exposure but does not encrypt the workspace itself or guarantee erasure.
- The local desktop UI streams uploads without multipart disk spooling; conversion may still need a plaintext workspace file. Small encrypted tables can be read in memory, and ordinary downloads normally stream from an authenticated encrypted snapshot rather than creating an additional plaintext staging file. Range requests still use plaintext staging. New workspaces use protected Windows ACLs for the owner and SYSTEM and require a filesystem supporting Windows access controls; failures are reported rather than silently using an unprotected workspace. Older workspaces are not retroactively protected.
- New Windows desktop inspection records use DPAPI directly. Existing inspection records remain plaintext until the separately confirmed **Protect existing inspection records** action in Settings. Back up data first; migrations cannot erase old copies, filesystem remnants, backups, or exports. Interrupted migration can be retried.
- New local Windows desktop consent receipts, consent job metadata and managed consent-job exports use the desktop vault. Settings provides separately confirmed actions for older receipts and job records. Back up first and close older app versions and workers; migration stops on unreadable or conflicting records and can be retried. Consent history can be downloaded as ordinary plaintext JSON or a password-protected AES ZIP; extracted files are plaintext and ZIP filenames and sizes remain visible. Use a long random passphrase and keep it safe.
- New local desktop audit entries are encrypted, minimize identifying data and use a transactionally coordinated integrity chain. Verification detects modifications or truncation against the stored chain head, but cannot detect deletion or rollback of the entire store without an external trusted checkpoint. Audit failures are logged and do not fall back to plaintext. Older audit files remain plaintext until the separately confirmed **Protect legacy audit files** action in Settings. That action encrypts existing files without establishing their historical integrity; exported legacy log entries are labeled unverified. Close older app versions and workers and back up first. Configured audit exports and other application logs can still contain plaintext.
- Other output-producing paths, older consent and audit records, backups, and exports outside those managed paths may remain plaintext. Upload parsing and processing can create plaintext temporary files, and some operations write plaintext before sealing it. After a crash, startup cleans abandoned lock-protected workspaces; older untracked temporary files and other plaintext remnants may remain. Deletion is not secure erasure. DPAPI-bound data is not protected from software running as the same Windows user, and losing access to the Windows profile can make encrypted data unreadable without a previously exported recovery file and matching data backup. Use device encryption and avoid sensitive data; the in-app privacy notice is a draft and requires review before release.

Desktop release security checklist
----------------------------------

- Acquire a code-signing certificate and configure a protected signing process before publishing. The current workflow generates SHA-256 checksums but does **not** sign the installer. Verify the Authenticode signature and timestamp on the final installer, then generate and publish its checksum. A checksum from the same download location is not proof of publisher identity.
- Test install, launch, sign-in, restart, sign-out, workspace deletion, and uninstall on a clean Windows machine. Verify the bundled privacy notice and that desktop analytics does not load. Do not publish an untested build.
- Before release, finalize the privacy notice and have qualified counsel assess applicable privacy and breach-notification obligations. Account deletion through a trusted service remains a release blocker for the advertised workflow.
- Prepare an incident response process: identify an owner and contact, restrict and preserve relevant evidence, contain the issue and revoke affected credentials, investigate scope and affected data, document decisions, and assess notification obligations and deadlines with counsel. Verify that monitoring, contacts, and backup/recovery procedures actually work; documenting them alone does not establish compliance.

Packaging a self-contained installer
----------------------------------

The repository includes helper scripts that prepare a bundled Python virtual environment and copy the Python app into `src-tauri` resources so the generated installer can run without a system Python.

Steps (recommended):

1. Prepare the bundled Python environment (creates `src-tauri/py` and `src-tauri/python_app`):

Windows (PowerShell):

```powershell
cd src-tauri/scripts
./prepare_python_env.ps1
```

macOS / Linux:

```bash
cd src-tauri/scripts
./prepare_python_env.sh
```

2. Build the Tauri installer (this will include the prepared `py` venv and `python_app` directory in the app bundle):

Windows:

```powershell
cd scripts
./package_windows.ps1
```

macOS / Linux:

```bash
cd scripts
./package_unix.sh
```

3. The built artifacts and installers appear under `src-tauri/target` (platform-specific subfolders).

Notes and caveats:
 - The packaging scripts create a virtualenv and install Python dependencies into it. The resulting installer includes that venv and the `fbroom` Python package directory so the app can run without a system Python.
 - This approach increases installer size (bundling a Python venv). Test installers on target platforms to ensure paths and file permissions are correct.
 - For maximum portability you can consider shipping a small native runtime (reimplementing the runtime in Rust) instead of bundling Python.



A tool to join data sources and automate data preparation. 

API cURL examples
------------------

Suggest buckets (GET):

```bash
curl -G 'http://127.0.0.1:3009/suggest-buckets' \
	--data-urlencode 'path=data/demo/customers.csv' \
	--data-urlencode 'col=age' \
	--data-urlencode 'strategy=quantile' \
	--data-urlencode 'n_buckets=4'
```

Write Parquet (POST):

```bash
curl -X POST 'http://127.0.0.1:3009/write-parquet' \
	-H 'Content-Type: application/json' \
	-d '{"path":"data/demo/customers.csv","out_path":"customers.parquet","compression":"snappy"}'
```

These examples appear in the API docs at `/docs` when the backend is running.

Explain recipe steps (GET):

```bash
curl -G 'http://127.0.0.1:3009/recipes/test_explain_abcdef/explain' \
	--data-urlencode 'sample_rows=5'
```

Response (excerpt):

```json
{
	"id": "test_explain_abcdef",
	"explanations": [
		{
			"step": {"action": "normalize", "column": "name", "params": {"case": "lower"}},
			"reason": "name appears to be a text column, so normalization is safe and deterministic.",
			"confidence": 0.75,
			"preview": {"column": "name", "before": ["Alice","Bob"], "after": ["alice","bob"]}
		}
	]
}
```
=======
FalconBroom is proprietary beta software. See [LICENSE](LICENSE) for the terms of personal and internal business evaluation.
>>>>>>> e9d50dd2c78a817b31f7e512b0137e9fc89bbb40
