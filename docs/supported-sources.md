# Supported data sources

These notes describe source-tree functionality; integrations may require configuration and may not be exposed in the published Windows installer.

## Demo and file picking

- A small demo dataset is available at `samples/demo/customers.csv`.
- Larger synthetic workflow examples and expected results are documented in
  [toy procurement and online orders](../samples/toy_workflow_test_data_20261225/README.md).
- A sample recipe is at `samples/demo_recipe.json` which runs imputations and normalization and writes to `data/output/customers_cleaned.csv`.
- Source offers direct uploads of CSV, TSV, text, Markdown, XLSX, DOCX,
  PPTX and Google shortcut files. Local exports of Google Workspace files can
  be uploaded as `.docx`, `.xlsx` or `.pptx`. Format support and limits differ
  between Source, Joins and reusable Workflows; see the
  [desktop user guide](desktop-user-guide.md).
- Reusable workflow manual inputs include CSV, TSV, flat JSON, supported
  Parquet and supported XLSX. Desktop automatic schedules can use uploaded
  inputs, exact local files, folders or SQLite tables. The browser can use
  uploaded vault inputs; its optional Windows helper can monitor folders,
  multiple explicitly registered exact files, or selected SQLite tables.
  Helper folder scans ignore subfolders. SQLite reads a bounded CSV snapshot;
  its table ordering is unspecified and it may use a SQLite shared-memory file.
- Desktop large CSV/TSV mode is limited to automatic schedules with one local
  file or folder and a restricted set of steps. Input, output and worker-memory
  budgets adapt to device resources; row, column, cell and CSV field-size
  safeguards remain. It does not raise general Source, Joins, SQLite snapshot
  or manual-workflow limits. See
  [large scheduled inputs](workflow-testing.md#large-scheduled-csv-or-tsv-inputs).
- Browser large CSV/TSV mode also accepts one input and a restricted set of
  workflow steps, but streams input and output through the cloud API/worker.
  Its byte budgets depend on current server memory, commit and vault storage;
  row, column, cell and execution-time safeguards still apply. A capacity check
  is not a resource reservation.
- Browser standard uploads are stored in the account vault. Helper-selected
  SQLite databases remain on the computer, but selected table snapshots are
  uploaded for cloud processing. Helper-mediated scheduled output delivery
  downloads completed outputs to a registered local folder; it does not make
  cloud processing local. See the [browser guide](browser-user-guide.md), the
  [helper guide](local-folder-helper.md), and the
  [browser test guide](browser-testing.md).

## Google Drive authenticated fetches

- To fetch Google Docs, Sheets, and Slides shortcuts directly from Drive, set `FALCONBROOM_GOOGLE_DRIVE_ACCESS_TOKEN` to a valid OAuth access token.
- The backend will export Google Workspace files through the Drive API when a shortcut JSON contains a Drive URL or file ID.
- If no token is configured, Google shortcut uploads still persist as metadata, and local exports continue to work.

## Backend source connectors

- These are backend/API capabilities, not a promise that every connector is
  available in the local Windows desktop interface or account-isolated mode.
- The API accepts local files, `file://` URIs, `http://` and `https://` downloads, `s3://bucket/key` objects, and warehouse-style URIs for SQLite or DuckDB.
- Warehouse URIs materialize query results to a cached CSV before profiling or previewing them, for example `sqlite:///data/demo/sample.db?table=people` or `duckdb:///data/demo/sample.duckdb?query=SELECT%20*%20FROM%20people`.
- Use `POST /resolve-source` to inspect how a source was resolved and where the materialized file lives.

The SQLite and DuckDB URIs above are illustrative examples; their database paths are not confirmed bundled fixtures. Never share OAuth access tokens in public documentation or commits.
