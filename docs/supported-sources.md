# Supported data sources

These notes describe source-tree functionality; integrations may require configuration and may not be exposed in the published Windows installer.

## Demo and file picking

- A small demo dataset is available at `samples/demo/customers.csv`.
- A sample recipe is at `samples/demo_recipe.json` which runs imputations and normalization and writes to `data/output/customers_cleaned.csv`.
- The frontend now uploads files directly from the Source tab. Local exports of Google Workspace files work when you upload the exported `.docx`, `.xlsx`, or `.pptx` file.

## Google Drive authenticated fetches

- To fetch Google Docs, Sheets, and Slides shortcuts directly from Drive, set `FALCONBROOM_GOOGLE_DRIVE_ACCESS_TOKEN` to a valid OAuth access token.
- The backend will export Google Workspace files through the Drive API when a shortcut JSON contains a Drive URL or file ID.
- If no token is configured, Google shortcut uploads still persist as metadata, and local exports continue to work.

## Backend source connectors

- The API accepts local files, `file://` URIs, `http://` and `https://` downloads, `s3://bucket/key` objects, and warehouse-style URIs for SQLite or DuckDB.
- Warehouse URIs materialize query results to a cached CSV before profiling or previewing them, for example `sqlite:///data/demo/sample.db?table=people` or `duckdb:///data/demo/sample.duckdb?query=SELECT%20*%20FROM%20people`.
- Use `POST /resolve-source` to inspect how a source was resolved and where the materialized file lives.

The SQLite and DuckDB URIs above are illustrative examples; their database paths are not confirmed bundled fixtures. Never share OAuth access tokens in public documentation or commits.
