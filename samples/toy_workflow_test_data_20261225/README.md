# Synthetic toy procurement and online-order workflow data

These are entirely fictional test records, not real businesses or customers.
Each CSV contains 2,000-4,000 data rows, excluding its header. Each worksheet
in the two XLSX files contains 3,000 or 4,000 data rows. All amounts are USD;
amounts are illustrative rather than accounting guidance. Keep original
copies and use separate working copies for schedule and schema-change tests.

## Files

| File | Rows | Purpose |
| --- | ---: | --- |
| `procurement_baseline.csv` | 3,000 | Clean purchase-order lines; unique `po_line_id`. |
| `procurement_next.csv` | 3,000 | Changed snapshot with the same columns. |
| `procurement_schema_changed.csv` | 3,000 | Baseline with `vendor_id` renamed to `supplier_id` and `shipping_method` added. |
| `supplier_invoices.csv` | 3,000 | One invoice line per purchase-order line with matching amounts. |
| `supplier_invoices_exceptions.csv` | 3,000 | One missing key, one extra key, one amount difference and one invalid amount. |
| `supplier_invoices_duplicate_key.csv` | 3,000 | One duplicate right-side key for join rejection. |
| `online_orders_baseline.csv` | 4,000 | Clean online orders; unique `order_id`. |
| `online_orders_next.csv` | 4,000 | Changed snapshot with the same columns. |
| `online_orders_dirty.csv` | 4,000 | Duplicate and blank order IDs, invalid and mismatched totals, a negative quantity, whitespace/case variation, and a blank region. |
| `online_orders_expected_open.csv` | 2,400 | Expected result of filtering baseline orders to `status` equals `open`. |
| `order_payments.csv` | 4,000 | One payment per order with matching amounts. |
| `order_payments_exceptions.csv` | 4,000 | One missing key, one extra key, one amount difference and one invalid amount. |
| `order_payments_duplicate_key.csv` | 4,000 | One duplicate right-side key for join rejection. |
| `toy_catalog.csv` | 2,000 | Unique `sku` lookup for order and procurement joins. |
| `procurement_workbook.xlsx` | 3,000 per sheet | `Procurement` and `Invoices` worksheets, matching the clean CSVs. |
| `online_orders_workbook.xlsx` | 4,000 per sheet | `Orders` and `Payments` worksheets, matching the clean CSVs. |

The XLSX files contain simple worksheets without formula cells. Select the
intended worksheet explicitly when uploading and when creating a workflow.
They are not designed to test advanced workbook features.

## Suggested tests

Follow the app's [workflow testing guide](../../docs/workflow-testing.md) for
the current review, approval, scheduling and account requirements.

1. **Basic run and branches:** Create and approve a blank workflow from
   `online_orders_baseline.csv`. Filter `status` equals `open`; the full output
   should have 2,400 rows. The supplied expected CSV can be used as a synthetic
   workflow test case; both files are below the individual 512 KiB limit.
   Alternatively, create a named branch for `open` and retain the full output
   as another named output.
2. **Joins:** Left-join orders to `toy_catalog.csv` on `sku`, or join
   procurement to `supplier_invoices.csv` on `po_line_id`. All 4,000 orders
   and all 3,000 procurement lines respectively should match. Catalog keys
   are unique; the procurement and invoice keys are one-to-one. Save the join
   in an approved workflow version for scheduled runs.
3. **Financial matching:** Configure the saved procurement/invoice join with
   `line_total` and `invoice_total`, or the order/payment join on `order_id`
   with `order_total` and `payment_total`. Clean pairs match exactly with
   zero tolerance. Their exception counterparts contain one unmatched key on
   each side, one $1.00 difference and one invalid amount. The separate
   duplicate-key files test right-side join rejection; a warning-level
   financial check does not override that restriction.
4. **Quality checks:** Require unique, nonempty `order_id` values and compare
   `unit_price` to `order_total` using a less-than-or-equal rule. The dirty
   orders include a duplicate ID, a blank ID, an invalid `order_total`, and a
   separate numeric row where `unit_price` exceeds `order_total`. Compare
   warning and blocking behavior and inspect findings. The sum of `line_total`
   for clean procurement is **483,965.00**; the sum of `order_total` for
   clean orders is **323,770.00**, before filtering or transformations. Use
   these for expected-total checks on the respective unchanged inputs.
5. **Change reports and reconciliation:** Run the baseline and then the
   corresponding next snapshot using a non-branched workflow with no steps
   that alter or filter these rows. Key procurement by `po_line_id` and orders
   by `order_id`. For each comparison, keep the same input identity, such as
   by replacing an exact-file schedule's working copy at the same path.
   Expected counts:

   | Dataset | Added | Removed | Changed | Unchanged |
   | --- | ---: | ---: | ---: | ---: |
   | Procurement | 25 | 25 | 40 | 2,935 |
   | Orders | 40 | 40 | 60 | 3,900 |

   The changes are to `status`; the other retained rows are unchanged. Compare
   full outputs as well as counts. Incremental reports still produce full
   outputs and have a 10,000-row total baseline limit.
6. **Schema approval:** Run an exact-file schedule on a working copy of the
   procurement baseline, then replace that copy with the schema-changed file.
   Review the pause, map the renamed column, explicitly approve the extra
   column if desired, and resume. Test a simple workflow without a saved join
   first; schema approval does not remap saved join keys.
7. **Workbooks:** Create separate workbook workflows using the `Procurement`
   or `Orders` worksheet, approve, review, run, and inspect both worksheets in
   each downloaded XLSX. For a saved join, select the appropriate worksheet
   in each uploaded workbook; joined results are CSV.
8. **Schedules and connections:** Use separate CSV-compatible approved
   upstream and downstream schedules. After an upstream success, connect its
   CSV output to a downstream workflow whose required columns match. Run
   again and inspect queue status, output and lineage. Test pauses and
   recovery using working copies and the detailed guide; the files alone do
   not simulate interruptions or establish schedules.
9. **Folder matching:** Copy a main CSV and its join CSV into separate test
   folders under the same filename stem, for example `batch.csv` in each.
   Use `procurement_baseline.csv` and `supplier_invoices.csv` as the samples.
   Wait for the documented settling period and verify the completed result.

These files are much smaller than the 100 MiB large-file limit and are not a
large-file or performance benchmark. Automatic scheduling requires the app
to remain open and signed in; always inspect the actual outputs and findings.
