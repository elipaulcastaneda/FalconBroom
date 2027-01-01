PRIVACY & TEST DATA POLICY

Purpose
- Explain how consent/PII in local `data/` and browser/cloud test workflows is
  handled for partner testing.
- Provide a retention policy and safe deletion steps.
- Offer minimal partner-facing instructions and disclaimers.
- This is a test-data policy, not the customer privacy notice. FalconBroom's
  draft notice is in `docs/customer-privacy-notice-draft.md`.

Consent & PII
- The `data/` folder may contain consent records, user profiles, uploads and other production-like artifacts.
- Browser uploads, workflow records, helper snapshots and outputs are sent to
  the configured account API and may remain on its persistent server volume.
  At-rest encryption does not mean end-to-end encryption; the service decrypts
  data for authorized processing. Browser file and folder uploads, monitored
  exact-file/folder snapshots, selected local SQLite table snapshots, queued
  helper deliveries and completed outputs may be processed or stored there.
  Large CSV/TSV inputs are streamed to the service and processed subject to
  current server resources and workflow safeguards. Helper paths stay in its
  local settings file; the service receives registered display names and
  identifiers, not the Windows paths. Use synthetic data for tests and review
  the
  [customer privacy notice draft](docs/customer-privacy-notice-draft.md) and
  [browser deployment guide](docs/browser-mvp-deployment.md).
- Encrypted scheduled browser ZIP delivery can store the schedule passphrase
  encrypted at rest in the account workspace so the cloud worker can run
  unattended. The service can access it while processing. Account backups
  include account-owned schedule records, including a remembered delivery
  passphrase, inside the backup archive protected by the separate backup
  passphrase. Backup files and passphrases are local copies; keep them
  separately and use synthetic accounts for restore tests.
- Browser notifications are configured per schedule and use Chrome's
  Notifications API only while the signed-in page is open. They do not use
  Web Push. Desktop Windows notifications are a separate local feature.
- On the updated Windows desktop app, managed uploads and their metadata,
  recipes, history, snapshots and supported outputs are encrypted using a key
  protected by the current Windows user profile. New inspections are protected;
  older inspections require the separately confirmed Settings action. New local
  consent receipts, consent job metadata and managed consent-job exports are
  encrypted; older records require separate Settings actions. New desktop audit
  entries are encrypted; legacy audit files need a separate Settings action and
  remain historically unverified. Ordinary downloaded exports, other logs and
  configured audit exports can be plaintext. Other
  data and temporary files may remain plaintext. See the draft notice for limits.
- In the account-isolated local desktop, saved workflow drafts and checkpoints
  are stored in the account's encrypted workspace. They can include instructions,
  recipe JSON and editor settings. Older versions may have stored different
  records or plaintext sidecars. Deleting an upload does not guarantee removal
  of related workflow records, outputs, history or copies.
- Automatic schedules may retain encrypted snapshots and output records in that
  workspace. Retention cleanup is reviewed and confirmed item by item, not
  automatic; originals, delivered files, backups and remnants remain. See the
  [browser user guide](docs/browser-user-guide.md),
  [local-folder helper guide](docs/local-folder-helper.md) and draft notice
  for folder, SQLite, scheduled delivery, notification and large-worker
  details.
- Before sharing the repository or a snapshot with partners, ensure consent records and PII are either:
  - replaced by synthetic records (preferred), or
  - removed entirely from the distribution.

Sanitization tool
- Use `scripts/sanitize_data.py` to create a sanitized copy of runtime data into `samples/sanitized/`.
- The script redacts known PII fields (emails, usernames) and replaces them with safe placeholders.
- It does not overwrite original files by default. To apply in-place, run with `--inplace` and confirm the prompt.

Retention guidance (test environment)
- A 30-day review is intended for partner test data; it is not automatically
  enforced and is not a guaranteed deletion deadline.
- After 30 days the following should occur:
  - manual review and explicit deletion of any data that contains real PII, or
  - automatic deletion using `scripts/clear_test_data.ps1` (or equivalent) after confirmation.

How to delete test data
- To remove repository test runtime data locally, after checking the target:

  PowerShell:

    .\scripts\clear_test_data.ps1

  The script operates on `data/` under the current working directory, not
  necessarily the installed desktop app's data directory. It prompts for
  confirmation and suppresses some deletion errors; verify the result. It
  does not guarantee secure erasure or remove backups and other copies.
- This test-data policy does not guarantee deletion from a hosted account
  service. Use the account deletion controls only in a verified test
  deployment, and inspect its completion status; local cleanup does not remove
  hosted copies. For help or privacy requests, use the contact in the draft
  notice and identify the account without sending passwords or file contents.

Partner terms & disclaimers (minimal)
- This repository snapshot is provided for limited testing only.
- Do not use real customer or production data in partner test environments unless you have explicit consent and contractual permission.
- By using this snapshot partners agree to:
  - Use only synthetic or anonymized data unless explicit permission is granted.
  - Report any data exposure incidents immediately to the project owner.
  - Delete any copies of test data after testing or upon request.

Contact
- For questions or to request a sanitized snapshot, contact the project owner.
