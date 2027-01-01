# Backend API examples

Start the backend using the [development guide](development.md). These examples use the local development server, not a public production API. The sample CSV path is relative to the repository root.


Suggest buckets (GET):

```bash
curl -G 'http://127.0.0.1:3009/suggest-buckets' \
	--data-urlencode 'path=samples/demo/customers.csv' \
	--data-urlencode 'col=age' \
	--data-urlencode 'strategy=quantile' \
	--data-urlencode 'n_buckets=4'
```

Write Parquet (POST):

```bash
curl -X POST 'http://127.0.0.1:3009/write-parquet' \
	-H 'Content-Type: application/json' \
	-d '{"path":"samples/demo/customers.csv","out_path":"customers.parquet","compression":"snappy"}'
```

These examples appear in the API docs at `/docs` when the backend is running.

## Browser account backup and local-helper routes

The browser account-backup UI calls these cloud-only authenticated routes:

- `POST /account/vault-backup/export` accepts a JSON `passphrase` and returns
  a passphrase-encrypted `.fbaccountbackup` download. Use a passphrase of at
  least 20 characters.
- `POST /account/vault-backup/restore` accepts a multipart backup file and
  passphrase, and merges missing account-owned files without replacing
  existing files. The archive is bound to the same authenticated account.

The optional Windows helper uses routes under `/desktop/local-folder-helper`.
Pairing and device listing/revocation use the signed-in account. The helper's
subsequent requests use its paired device credential; do not copy that
credential into examples or logs.

- Pair/list/revoke: `POST .../pair`, `GET .../devices`,
  `POST .../devices/{device_id}/revoke`.
- Register and remove monitored folders, exact files, SQLite databases and
  delivery folders: `PUT` on `.../folders`, `.../files`,
  `.../sqlite-databases` and `.../delivery-folders`, with corresponding
  `DELETE .../folders/{folder_id}`, `.../files/{file_id}`,
  `.../sqlite-databases/{database_id}` and
  `.../delivery-folders/{folder_id}` routes.
- Upload input snapshots: `POST .../upload` or `POST .../upload-large-input`.
  Queue a changed-source snapshot with `POST .../schedules/{schedule_id}/snapshots`.
- Poll schedules and output deliveries: `GET .../schedules` and
  `GET .../schedules/{schedule_id}/deliveries/{delivery_id}`. After safely
  publishing a verified output locally, acknowledge it with
  `POST .../schedules/{schedule_id}/deliveries/{delivery_id}/ack`.

These are implementation routes, not a public API stability promise. Use the
browser/helper interfaces rather than manually issuing credential-bearing
requests. For the test plan, see
[browser and local-helper testing](browser-testing.md); for deployment and
security constraints, see the [browser deployment guide](browser-mvp-deployment.md).

Explain recipe steps (GET):

Replace `test_explain_abcdef` with an existing recipe ID from your development
workspace; the example ID is not a bundled recipe.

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
