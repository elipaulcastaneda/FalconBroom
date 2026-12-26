export function groupWorkflowVersions(workflows, showArchived = false) {
  const groups = new Map()
  for (const workflow of workflows) {
    if (!showArchived && workflow.status === 'archived') continue
    const key = workflow.family_id || workflow.id
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(workflow)
  }
  return [...groups.entries()].map(([id, versions]) => ({
    id,
    versions: versions.sort((a, b) => b.version - a.version),
    name: versions[0].name,
  }))
}

const CONFIGURATION = [
  ['Required columns', 'expected_columns', []],
  ['Main worksheet', 'sheet_name', null],
  ['Main input steps', 'steps', []],
  ['Saved join', 'join_template', null],
  ['Additional joins', 'additional_join_templates', []],
  ['Post-join steps', 'post_steps', []],
  ['Additional worksheet steps', 'sheet_steps', []],
  ['Main quality rules', 'quality_rules', []],
  ['Worksheet quality rules', 'sheet_quality_rules', []],
  ['Financial matching', 'financial_matches', []],
  ['Branches and named outputs', 'branch_graph', null],
]

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical)
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]))
  }
  return value
}

export function compareWorkflowConfiguration(base, draft) {
  return CONFIGURATION.map(([label, key, fallback]) => {
    const before = canonical(base[key] ?? fallback)
    const after = canonical(draft[key] ?? fallback)
    return { label, before, after, changed: JSON.stringify(before) !== JSON.stringify(after) }
  })
}

export function workflowRunProgress({ workflow, fileChosen, uploaded, columnsLoaded, mappingComplete, joinsReady, editingJoins, pendingInputWorkflows, review, acceptFailures, completed }) {
  if (!workflow) return { step: 1, action: 'Choose a workflow version.' }
  if (workflow.status === 'draft') return { step: 1, action: 'Review and approve this draft, or select an approved version.' }
  if (workflow.status === 'archived') return { step: 1, action: 'Restore this version or select an approved version.' }
  if (review) {
    return { step: 3, action: review.quality_blocked && !acceptFailures
      ? 'Review the blocking quality findings and choose how to proceed.'
      : 'Review the results, then confirm the run.' }
  }
  if (completed) return { step: 4, action: 'Find the completed run in History & export.' }
  if (!uploaded) return { step: 2, action: fileChosen
    ? 'Select Upload and match columns.'
    : 'Choose a file and upload it for column matching.' }
  if (!columnsLoaded) return { step: 2, action: 'Select a worksheet or resolve the input issue to load its columns.' }
  if (!mappingComplete) return { step: 2, action: 'Match every required column.' }
  if (editingJoins) return { step: 2, action: 'Save or cancel join edits before validating.' }
  if (pendingInputWorkflows) return { step: 2, action: 'Save and approve the join version to use the selected input cleaning.' }
  if (!joinsReady) return { step: 2, action: 'Upload and configure each join input.' }
  return { step: 2, action: 'Select Validate and review.' }
}

export function workflowHistoryTarget(history, runId) {
  const found = Boolean(runId) && history.some(run => run.id === runId)
  return found
    ? { href: `#workflow-history-run-${runId}`, label: 'View related run in history' }
    : { href: '#workflow-history', label: 'View workflow run history' }
}
