export function evidenceFor(run) {
  const stages = [run.join, ...(run.additional_joins || [])].filter(Boolean)
  return {
    notice: 'This report is based on saved run history. It is not a digital signature or proof of external delivery. Names and column labels may be sensitive.',
    run_id: run.id,
    status: run.status,
    workflow: { name: run.workflow_name, version: run.workflow_version, id: run.workflow_id },
    started_at: run.started_at,
    finished_at: run.finished_at,
    engine: run.engine_version,
    input: { name: run.input_name, sha256: run.input_sha256, rows: run.input_rows,
      scheduled_names: run.automatic_input_names },
    joins: stages.map(stage => ({ name: stage.source_path?.split(/[\\/]/).pop(), sha256: stage.sha256,
      left_key: stage.left_key, right_key: stage.right_key, join_type: stage.join_type })),
    mappings: run.column_mapping,
    output: { rows: run.output_rows, columns: run.output_columns, sha256: run.output_sha256, named_outputs: run.output_manifest?.map(
      output => ({ name: output.name, rows: output.rows, columns: output.columns }),
    ) },
    steps: run.steps?.map(step => Object.fromEntries(
      ['action', 'branch', 'sheet_name', 'input_index', 'rows_before', 'rows_after', 'changed', 'matched_rows', 'unmatched_rows']
        .filter(key => step[key] !== undefined).map(key => [key, step[key]]),
    )),
    quality_findings: run.quality_findings?.map(item => Object.fromEntries(
      ['rule_index', 'type', 'severity', 'column', 'failed_count', 'message', 'output_name', 'sheet_name']
        .filter(key => item[key] !== undefined).map(key => [key, item[key]]),
    )),
    quality_override: run.quality_override && { accepted_at: run.quality_override.accepted_at,
      failed_rules: run.quality_override.failed_rules },
    validation: run.validation && { coverage: run.validation.coverage, reviewed_at: run.validation.reviewed_at,
      extra_columns: run.validation.extra_columns },
  }
}

export function formatEvidence(run, format) {
  const report = JSON.stringify(evidenceFor(run), null, 2)
  if (format === 'json') return { text: report, type: 'application/json' }
  if (format === 'html') {
    const escaped = report.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    return { text: `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Workflow evidence</title></head><body><h1>Workflow evidence</h1><pre>${escaped}</pre></body></html>`, type: 'text/html' }
  }
  if (format === 'md') return { text: `# Workflow evidence\n\n${report.split('\n').map(line => `    ${line}`).join('\n')}\n`, type: 'text/markdown' }
  throw new Error('Unsupported evidence report format.')
}
