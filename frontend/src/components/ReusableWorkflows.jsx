import React, { useEffect, useRef, useState } from 'react'
import { BACKEND } from '../config'
import { uploadRequest } from '../uploadRequest.mjs'
import { saveResponseAsFile, saveResponseToDirectory } from '../browserFileAccess.mjs'
import WorkflowTestCases from './WorkflowTestCases'
import AutomaticWorkflowSchedules from './AutomaticWorkflowSchedules'
import BranchGraphEditor from './BranchGraphEditor'
import WorkflowEvidence from './WorkflowEvidence'
import FinancialMatchCounts from './FinancialMatchCounts'
import { compareWorkflowConfiguration, groupWorkflowVersions, workflowRunProgress } from '../workflowPresentation.mjs'

async function jsonRequest(request, url, options) {
  const response = await request(url, options)
  const result = await response.json()
  if (!response.ok) {
    throw new Error(typeof result.detail === 'string' ? result.detail : `Request failed (${response.status})`)
  }
  return result
}

function PreviewTable({ title, columns, rows }) {
  return <div>
    <h4>{title}</h4>
    <div className="table-wrap">
      <table className="source-table">
        <thead><tr>{columns.map(column => <th key={column}>{column}</th>)}</tr></thead>
        <tbody>{rows.map((row, index) => <tr key={index}>
          {row.map((value, column) => <td key={column}>{value === null ? '' : String(value)}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </div>
}

function describeRule(rule) {
  const tag = rule.severity === 'warn' ? 'Warn' : 'Block'
  switch (rule.type) {
    case 'not_empty': return `${tag}: ${rule.column} has no empty values`
    case 'unique': return `${tag}: ${rule.column} values are unique`
    case 'allowed_values': return `${tag}: ${rule.column} is one of ${rule.values.length} allowed values`
    case 'number_range': return `${tag}: ${rule.column} is a number${rule.min != null ? ` ≥ ${rule.min}` : ''}${rule.max != null ? ` ≤ ${rule.max}` : ''}`
    case 'date_range': return `${tag}: ${rule.column} is a ${rule.format} date${rule.min != null ? ` on or after ${rule.min}` : ''}${rule.max != null ? ` on or before ${rule.max}` : ''}`
    case 'column_compare': return `${tag}: ${rule.column} ${rule.operator.replaceAll('_', ' ')} ${rule.other_column} within ${rule.tolerance}`
    case 'total_matches': return `${tag}: total of ${rule.column} matches ${rule.other_column ? `total of ${rule.other_column}` : rule.expected} within ${rule.tolerance}`
    case 'min_rows': return `${tag}: at least ${rule.value} output rows`
    default: return `${tag}: at most ${rule.value} output rows`
  }
}

function ApprovedWorkflowSummary({ workflow }) {
  const joins = [workflow.join_template, ...(workflow.additional_join_templates || [])].filter(Boolean)
  const sheetRules = workflow.sheet_quality_rules || []
  const outputRules = (workflow.branch_graph?.outputs || []).flatMap(output =>
    (output.rules || []).map(rule => ({ ...rule, output_name: output.name })))
  const rules = [
    ...(workflow.quality_rules || []).map(rule => ({ ...rule, target: 'Main output' })),
    ...sheetRules.flatMap(sheet => sheet.rules.map(rule => ({ ...rule, target: `Worksheet ${sheet.sheet_name}` }))),
    ...outputRules.map(rule => ({ ...rule, target: `Output ${rule.output_name}` })),
  ]
  const graphNodes = workflow.branch_graph?.nodes || []
  const hasSteps = workflow.steps.length || workflow.post_steps?.length
    || workflow.sheet_steps?.length || graphNodes.length

  return <section className="workflow-approved-summary" aria-label="Approved workflow details">
    <div className="workflow-approved-summary-heading">
      <h3>Approved workflow details</h3>
      <p>Version {workflow.version} is approved. This is the configuration used when you run this version.</p>
    </div>
    <div className="workflow-approved-summary-grid">
      <div>
        <h4>Main input</h4>
        {workflow.sheet_name && <p>Workbook worksheet: {workflow.sheet_name}</p>}
        <p>Required columns: {workflow.expected_columns.join(', ') || 'None'}</p>
      </div>
      <div>
        <h4>Processing</h4>
        {!hasSteps && <p>No cleaning or transformation steps; input values pass through.</p>}
        {workflow.steps.length > 0 && <div><strong>Main input steps</strong><ol>
          {workflow.steps.map((step, index) => <li key={`main-${index}`}>{describeStep(step)}</li>)}
        </ol></div>}
        {(workflow.post_steps || []).length > 0 && <div><strong>After saved joins</strong><ol>
          {workflow.post_steps.map((step, index) => <li key={`post-${index}`}>{describeStep(step)}</li>)}
        </ol></div>}
        {(workflow.sheet_steps || []).map(sheet => <div key={sheet.sheet_name}>
          <strong>Worksheet {sheet.sheet_name}</strong><ol>
            {sheet.steps.map((step, index) => <li key={index}>{describeStep(step)}</li>)}
          </ol>
        </div>)}
        {graphNodes.length > 0 && <div><strong>Branch workflow nodes</strong><ol>
          {graphNodes.map((node, index) => <li key={node.id || index}>
            {node.type === 'join'
              ? `${node.id}: join ${node.left_key} to ${node.right_key} (${node.join_type})`
              : `${node.id}: ${describeStep(node.step)}`}
          </li>)}
        </ol></div>}
      </div>
      <div>
        <h4>Saved joins</h4>
        {joins.length === 0
          ? <p>No saved joins.</p>
          : <ol>{joins.map((join, index) => <li key={index}>
            {join.left_key} to {join.right_key} ({join.join_type}); required second-input columns: {(join.expected_columns || []).join(', ')}.
            {join.input_workflow && ` Input cleaning: ${join.input_workflow.name}, version ${join.input_workflow.version}.`}
          </li>)}</ol>}
      </div>
      <div>
        <h4>Quality checks</h4>
        {rules.length === 0 && !(workflow.financial_matches || []).length
          ? <p>No quality or financial checks configured.</p>
          : <ul>
            {rules.map((rule, index) => <li key={`rule-${index}`}>{rule.target}: {describeRule(rule)}</li>)}
            {(workflow.financial_matches || []).map((match, index) => <li key={`match-${index}`}>
              Join {match.stage}: {match.rule.left_amount} against {match.rule.right_amount}; tolerance {match.rule.tolerance}; {match.rule.severity}.
            </li>)}
          </ul>}
      </div>
      <div>
        <h4>Outputs</h4>
        {workflow.branch_graph?.outputs?.length
          ? <ul>{workflow.branch_graph.outputs.map(output => <li key={output.name}>{output.name} from stage {output.node} (CSV)</li>)}</ul>
          : <p>Main workflow result.</p>}
      </div>
    </div>
  </section>
}

function DraftVersionComparison({ workflow, versions, sessionBaseId }) {
  const [baseId, setBaseId] = useState(versions.some(item => item.id === sessionBaseId) ? sessionBaseId : '')
  const base = versions.find(item => item.id === baseId)
  const sessionBaseAvailable = versions.some(item => item.id === sessionBaseId)
  const changes = base ? compareWorkflowConfiguration(base, workflow).filter(item => item.changed) : []
  return <details className="workflow-details">
    <summary>Compare this draft with another version</summary>
    <p>{sessionBaseAvailable
      ? 'The base selected when creating this draft is shown for this session. Parent relationships are not stored.'
      : 'The parent version is not recorded. Select the version you used as the base; version numbers alone do not establish ancestry.'} This comparison is read-only.</p>
    {versions.length === 0 ? <p>No other versions in this workflow family are available.</p> : <>
      <label>Compare with <select value={baseId} onChange={event => setBaseId(event.target.value)}>
        <option value="">Select a version</option>
        {versions.map(item => <option key={item.id} value={item.id}>{item.name} · version {item.version} ({item.status})</option>)}
      </select></label>
      {base && (changes.length === 0
        ? <p>No configuration differences found.</p>
        : <div>
          <p>Changed sections: {changes.map(change => change.label).join(', ')}.</p>
          {changes.map(change => <details key={change.label}>
            <summary>{change.label}</summary>
            <div className="workflow-comparison-grid">
              <div><strong>Selected version {base.version}</strong><pre>{JSON.stringify(change.before, null, 2)}</pre></div>
              <div><strong>Draft version {workflow.version}</strong><pre>{JSON.stringify(change.after, null, 2)}</pre></div>
            </div>
          </details>)}
        </div>)}
    </>}
  </details>
}

function QualityFindings({ findings }) {
  if (!findings?.length) return null
  return <ul>{findings.map((item, index) => <li key={index}>
    <strong>{item.severity === 'block' ? 'Stops the run unless you continue' : 'Warning'}:</strong> {item.output_name ? `Output ${item.output_name}: ` : ''}{item.sheet_name ? `Worksheet ${item.sheet_name}: ` : ''}{item.message}
    {item.sample_rows?.length > 0 && ` First affected rows: ${item.sample_rows.join(', ')}.`}
    {item.type === 'financial_match' && <FinancialMatchCounts counts={item.counts} />}
  </li>)}</ul>
}

function RunComparison({ comparison }) {
  if (!comparison) return null
  const change = item => item ? `${item.previous} → ${item.current} (${item.change >= 0 ? '+' : ''}${item.change}${item.percent == null ? '' : `, ${item.percent}%`})` : 'n/a'
  return <div>
    <strong>Compared with the previous completed run{comparison.previous_finished_at ? ` (${new Date(comparison.previous_finished_at).toLocaleString()})` : ''}</strong>
    <ul>
      <li>Input rows: {change(comparison.input_rows)}</li>
      <li>Output rows: {change(comparison.output_rows)}</li>
      {comparison.columns_added.length > 0 && <li>New output columns: {comparison.columns_added.join(', ')}</li>}
      {comparison.columns_removed.length > 0 && <li>Missing output columns: {comparison.columns_removed.join(', ')}</li>}
      {comparison.same_input && <li>The input file is identical to the previous run.</li>}
      {!comparison.same_workflow_version && <li>The workflow version changed.</li>}
    </ul>
    {comparison.notes.map(note => <p role="alert" key={note}>{note}</p>)}
  </div>
}

function OutputComparison({ comparison }) {
  if (!comparison) return null
  return <div>
    <strong>Named outputs compared with the previous completed run</strong>
    {comparison.added.length > 0 && <p>Added outputs: {comparison.added.join(', ')}</p>}
    {comparison.removed.length > 0 && <p>Removed outputs: {comparison.removed.join(', ')}</p>}
    {comparison.outputs.map(item => <p key={item.name}>{item.name}: {item.previous_rows} → {item.current_rows} rows.
      {item.columns_added.length > 0 && ` Added columns: ${item.columns_added.join(', ')}.`}
      {item.columns_removed.length > 0 && ` Removed columns: ${item.columns_removed.join(', ')}.`}
    </p>)}
  </div>
}

function describeStep(step) {
  const columns = Array.isArray(step.column) ? step.column.join(', ') : step.column
  if (step.action === 'normalize') {
    const operation = { lower: 'lowercase', upper: 'uppercase', trim: 'trim whitespace', title: 'title case', capitalize: 'capitalize' }[step.params?.case || 'lower']
    return `${operation}: ${columns}`
  }
  if (step.action === 'deduplicate') return `Remove duplicate rows${columns ? ` using ${columns}` : ''}`
  if (step.action === 'rename') return `Rename ${columns} to ${step.params.new_name}`
  if (step.action === 'drop_column') return `Remove columns: ${columns}`
  if (step.action === 'delete_row') return `Remove worksheet row ${step.params.row}`
  if (step.action === 'delete_rows_where') return `Remove rows where ${columns} exactly equals ${JSON.stringify(step.params.equals)}`
  if (step.action === 'insert_row') return `Insert a blank row at worksheet row ${step.params.row}`
  if (step.action === 'insert_column') return `Insert blank column ${step.params.new_name} at position ${step.params.position}`
  const mode = step.params?.mode === 'remove' ? 'Remove' : 'Keep'
  if (step.action === 'filter_rows') return `${mode} rows where ${columns} ${(step.params.op || '').replaceAll('_', ' ')}${step.params.values ? ` ${step.params.values.join(', ')}` : step.params.value !== undefined ? ` ${JSON.stringify(step.params.value)}` : ''}`
  if (step.action === 'replace') return `In ${columns}, replace the first literal occurrence of ${JSON.stringify(step.params.old)} with ${JSON.stringify(step.params.new)}`
  if (step.action === 'replace_values') return `In ${columns}, replace ${step.params.match === 'contains' ? 'text containing' : 'exactly'} ${JSON.stringify(step.params.find)} with ${JSON.stringify(step.params.replace)}`
  if (step.action === 'regex_replace') return `In ${columns}, replace regex ${JSON.stringify(step.params.pattern)} with ${JSON.stringify(step.params.replace)}${step.params.flags ? `; flags ${JSON.stringify(step.params.flags)}` : ''}`
  if (step.action === 'map') return `In ${columns}, map exact values using ${JSON.stringify(step.params.mapping)}`
  if (step.action === 'cast') return `Cast ${columns} to ${step.params.to}${step.params.fmt ? ` using ${step.params.fmt}` : ''}; invalid values stop the run`
  if (step.action === 'impute') return `Impute ${columns} using ${step.params.strategy}: ${JSON.stringify(step.params)}`
  if (step.action === 'conditional') return step.params.action_text
    ? `Conditional assignment ${JSON.stringify(step.params.action_text)} when ${JSON.stringify(step.params.condition)}`
    : `Set ${columns} to ${JSON.stringify(step.params.value)} when ${JSON.stringify(step.params.condition)}`
  if (step.action === 'split_column') return `Split ${columns} at ${JSON.stringify(step.params.delimiter)} into ${step.params.new_names.join(', ')}`
  if (step.action === 'merge_columns') return `Merge ${columns} into ${step.params.new_name}`
  if (step.action === 'calculate') return `Calculate ${step.params.new_name} = ${step.params.left} ${step.params.op} ${step.params.right_column ?? step.params.right_value}`
  if (step.action === 'group_summarize') return `Group by ${columns}: ${step.params.aggregations.map(item => `${item.function}${item.column ? ` of ${item.column}` : ''} as ${item.new_name}`).join('; ')}`
  if (step.action === 'pivot') return `Pivot: rows by ${columns}, columns from ${step.params.pivot_column}, ${step.params.function}${step.params.value_column ? ` of ${step.params.value_column}` : ''}`
  return 'Unsupported step'
}

const TRANSFORM_OPS = ['equals', 'not_equals', 'contains', 'not_contains', 'starts_with', 'ends_with', 'greater_than', 'less_than', 'at_least', 'at_most', 'is_empty', 'not_empty', 'in_list']
const EMPTY_TRANSFORM = {
  action: 'filter_rows', stage: 'main', column: '', mode: 'keep', op: 'equals', value: '', ignoreCase: false,
  find: '', replace: '', match: 'exact', delimiter: ',', names: '', newName: '', separator: ' ',
  left: '', calcOp: 'add', right: '', rightIsColumn: false, decimals: '', fn: 'sum', measure: '', pivotColumn: '',
}

function splitList(text) {
  return text.split(',').map(item => item.trim()).filter(Boolean)
}

function buildTransformStep(t) {
  const cols = splitList(t.column)
  const one = () => { if (cols.length !== 1) throw new Error('Enter one column name.'); return cols[0] }
  if (t.action === 'filter_rows') {
    const params = { op: t.op, mode: t.mode }
    if (t.ignoreCase) params.ignore_case = true
    if (t.op === 'in_list') params.values = splitList(t.value)
    else if (!['is_empty', 'not_empty'].includes(t.op)) params.value = t.value
    return { action: 'filter_rows', column: one(), params }
  }
  if (t.action === 'replace_values') {
    const params = { find: t.find, replace: t.replace, match: t.match }
    if (t.ignoreCase) params.ignore_case = true
    return { action: 'replace_values', column: one(), params }
  }
  if (t.action === 'split_column') return { action: 'split_column', column: one(), params: { delimiter: t.delimiter, new_names: splitList(t.names), keep_original: true } }
  if (t.action === 'merge_columns') {
    if (cols.length < 2) throw new Error('Enter at least two column names, separated by commas.')
    return { action: 'merge_columns', column: cols, params: { new_name: t.newName, separator: t.separator, keep_originals: false, skip_empty: true } }
  }
  if (t.action === 'calculate') {
    const params = { new_name: t.newName, left: t.left, op: t.calcOp }
    if (t.rightIsColumn) params.right_column = t.right
    else params.right_value = t.right
    if (t.decimals !== '') params.decimals = Number(t.decimals)
    return { action: 'calculate', column: null, params }
  }
  if (t.action === 'group_summarize') {
    const aggregations = [{ function: 'count', new_name: 'Rows' }]
    if (t.fn !== 'count') {
      if (!t.measure.trim()) throw new Error('Enter the column to summarize.')
      aggregations.push({ function: t.fn, column: t.measure.trim(), new_name: t.newName || `${t.fn} ${t.measure.trim()}` })
    }
    if (!cols.length) throw new Error('Enter the column(s) to group by.')
    return { action: 'group_summarize', column: cols, params: { aggregations } }
  }
  if (t.action === 'pivot') {
    if (!cols.length || !t.pivotColumn.trim()) throw new Error('Enter the row column(s) and the column whose values become headers.')
    const params = { pivot_column: t.pivotColumn.trim(), function: t.fn }
    if (t.fn !== 'count') params.value_column = t.measure.trim()
    return { action: 'pivot', column: cols, params }
  }
  throw new Error('Choose a transformation.')
}

export default function ReusableWorkflows({ request, DownloadLink, EncryptedExportOptions, downloadEncrypted, onSaveVersion, onSchedulesChanged, scheduleRevision, setSchedulePassphrase, schedulePassphrases, webMode = false, browserMode = false, helperAccountId = '', browserNotificationError = '', onBrowserNotificationsChange }) {
  const [workflows, setWorkflows] = useState([])
  const [history, setHistory] = useState([])
  const [schedules, setSchedules] = useState([])
  const [scheduleKind, setScheduleKind] = useState('folder')
  const [folder, setFolder] = useState('')
  const [firstDue, setFirstDue] = useState('')
  const [intervalDays, setIntervalDays] = useState('7')
  const [scheduleHint, setScheduleHint] = useState('')
  const [selected, setSelected] = useState('')
  const [file, setFile] = useState(null)
  const [uploadedPath, setUploadedPath] = useState('')
  const [sheets, setSheets] = useState([])
  const [sheetName, setSheetName] = useState('')
  const [inputColumns, setInputColumns] = useState([])
  const [mapping, setMapping] = useState({})
  const [joinEnabled, setJoinEnabled] = useState(false)
  const [joinFile, setJoinFile] = useState(null)
  const [joinPath, setJoinPath] = useState('')
  const [joinColumns, setJoinColumns] = useState([])
  const [joinSheets, setJoinSheets] = useState([])
  const [joinSheet, setJoinSheet] = useState('')
  const [leftKey, setLeftKey] = useState('')
  const [rightKey, setRightKey] = useState('')
  const [joinType, setJoinType] = useState('left')
  const [matchStage, setMatchStage] = useState('1')
  const [matchLeftAmount, setMatchLeftAmount] = useState('')
  const [matchRightAmount, setMatchRightAmount] = useState('')
  const [matchTolerance, setMatchTolerance] = useState('0')
  const [matchSeverity, setMatchSeverity] = useState('block')
  const [joinInputWorkflow, setJoinInputWorkflow] = useState('')
  const [additionalJoins, setAdditionalJoins] = useState([])
  const [editJoins, setEditJoins] = useState(false)
  const [structuralAction, setStructuralAction] = useState('delete_row')
  const [structuralRow, setStructuralRow] = useState('2')
  const [structuralPosition, setStructuralPosition] = useState('1')
  const [structuralColumn, setStructuralColumn] = useState('')
  const [structuralValue, setStructuralValue] = useState('')
  const [structuralSheet, setStructuralSheet] = useState('')
  const [transform, setTransform] = useState(EMPTY_TRANSFORM)
  const [advancedTransform, setAdvancedTransform] = useState('')
  const [transformSuggestions, setTransformSuggestions] = useState([])
  const [transformNote, setTransformNote] = useState('')
  const [review, setReview] = useState(null)
  const [suggestions, setSuggestions] = useState({})
  const [dismissed, setDismissed] = useState({})
  const [acceptFailures, setAcceptFailures] = useState(false)
  const [draftRules, setDraftRules] = useState([])
  const [ruleType, setRuleType] = useState('not_empty')
  const [ruleSheet, setRuleSheet] = useState('')
  const [ruleSeverity, setRuleSeverity] = useState('block')
  const [ruleColumn, setRuleColumn] = useState('')
  const [ruleValue, setRuleValue] = useState('')
  const [ruleMin, setRuleMin] = useState('')
  const [ruleMax, setRuleMax] = useState('')
  const [ruleDateFormat, setRuleDateFormat] = useState('YYYY-MM-DD')
  const [ruleThreshold, setRuleThreshold] = useState('')
  const [ruleFormulaPolicy, setRuleFormulaPolicy] = useState('legacy')
  const [ruleOtherColumn, setRuleOtherColumn] = useState('')
  const [ruleComparison, setRuleComparison] = useState('equal')
  const [ruleTotalMode, setRuleTotalMode] = useState('expected')
  const [ruleTolerance, setRuleTolerance] = useState('0')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [encrypted, setEncrypted] = useState(false)
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [approveChecked, setApproveChecked] = useState(false)
  const [archiveChecked, setArchiveChecked] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [deleteChecked, setDeleteChecked] = useState(false)
  const [comparePrevious, setComparePrevious] = useState('')
  const [compareCurrent, setCompareCurrent] = useState('')
  const [compareOutput, setCompareOutput] = useState('')
  const [compareKey, setCompareKey] = useState('')
  const [compareColumns, setCompareColumns] = useState([])
  const [valueComparison, setValueComparison] = useState(null)
  const [baselineFile, setBaselineFile] = useState(null)
  const [baselinePath, setBaselinePath] = useState('')
  const [baselineSheets, setBaselineSheets] = useState([])
  const [baselineSheet, setBaselineSheet] = useState('')
  const [inputCompareKey, setInputCompareKey] = useState('')
  const [inputProfile, setInputProfile] = useState(null)
  const [profileContext, setProfileContext] = useState('')
  const [deliveryStatus, setDeliveryStatus] = useState('')
  const [cleanupCandidates, setCleanupCandidates] = useState(null)
  const [graphText, setGraphText] = useState('')
  const [completedRunContext, setCompletedRunContext] = useState('')
  const [draftBases, setDraftBases] = useState({})

  const currentProfileContext = JSON.stringify([selected, uploadedPath, sheetName, mapping, baselinePath, baselineSheet, inputCompareKey])

  useEffect(() => { setInputCompareKey('') }, [selected])

  const previousRun = history.find(item => item.id === comparePrevious)
  const currentRun = history.find(item => item.id === compareCurrent)
  const namedOutputs = (previousRun?.output_manifest || []).filter(item =>
    (currentRun?.output_manifest || []).some(output => output.name === item.name))
  const comparingNamed = Boolean(previousRun?.output_manifest?.length || currentRun?.output_manifest?.length)
  const previousColumns = comparingNamed ? previousRun?.output_manifest?.find(item => item.name === compareOutput)?.columns || [] : previousRun?.output_columns || []
  const currentColumns = comparingNamed ? currentRun?.output_manifest?.find(item => item.name === compareOutput)?.columns || [] : currentRun?.output_columns || []
  const comparableColumns = previousColumns.filter(column => currentColumns.includes(column))

  async function compareValues(includeValues) {
    setBusy(true)
    setError('')
    setValueComparison(null)
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history/compare-values`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ other_run_id: comparePrevious, run_id: compareCurrent,
          key_column: compareKey, columns: compareColumns, include_values: includeValues, output_name: compareOutput || null }),
      })
      setValueComparison(result.comparison)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function uploadBaseline() {
    setBusy(true)
    setError('')
    setBaselinePath('')
    setBaselineSheets([])
    setBaselineSheet('')
    setInputProfile(null)
    try {
      const uploaded = await uploadInput(baselineFile)
      setBaselinePath(uploaded.source_path)
      if (baselineFile.name.toLowerCase().endsWith('.xlsx')) {
        const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/sheets`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: uploaded.source_path }),
        })
        setBaselineSheets(result.sheets)
        if (result.sheets.length === 1) setBaselineSheet(result.sheets[0])
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function compareInputProfile() {
    setBusy(true)
    setError('')
    setInputProfile(null)
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/compare-input-profiles`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: uploadedPath, sheet_name: sheetName || null, column_mapping: mapping,
          baseline_source_path: baselinePath, baseline_sheet_name: baselineSheet || null, key_column: inputCompareKey || null }),
      })
      setInputProfile(result.profile)
      setProfileContext(currentProfileContext)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function uploadInput(input) {
    if (/\.(json|parquet)$/i.test(input.name)) {
      return jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/upload-input`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', 'X-FalconBroom-Filename': encodeURIComponent(input.name) },
        body: input,
      })
    }
    const upload = uploadRequest(input, !webMode)
    return jsonRequest(request, `${BACKEND}${upload.path}`, upload.options)
  }

  async function refresh() {
    const [library, runs, reminders] = await Promise.all([
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows`),
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history`),
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/schedules`),
    ])
    setWorkflows(library.workflows)
    setHistory(runs.history)
    setSchedules(reminders.schedules)
  }

  useEffect(() => {
    let active = true
    Promise.all([
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows`),
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history`),
      jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/schedules`),
    ]).then(([library, runs, reminders]) => {
      if (active) {
        setWorkflows(library.workflows)
        setHistory(runs.history)
        setSchedules(reminders.schedules)
      }
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [request, scheduleRevision])

  async function uploadFile() {
    setError('')
    setReview(null)
    setUploadedPath('')
    setInputColumns([])
    setMapping({})
    setSheets([])
    setSheetName('')
    setStructuralSheet('')
    setBaselinePath('')
    setBaselineFile(null)
    setBaselineSheets([])
    setBaselineSheet('')
    setInputProfile(null)
    setBusy(true)
    try {
      const uploaded = await uploadInput(file)
      setUploadedPath(uploaded.source_path)
      if (file.name.toLowerCase().endsWith('.xlsx')) {
        const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/sheets`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: uploaded.source_path }),
        })
        setSheets(result.sheets)
        const chosen = result.sheets.includes(workflow.sheet_name) ? workflow.sheet_name : result.sheets.length === 1 ? result.sheets[0] : ''
        setSheetName(chosen)
        if (chosen) await loadColumns(uploaded.source_path, chosen)
        return
      }
      await loadColumns(uploaded.source_path, null)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function loadColumns(sourcePath, sheet) {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/columns`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: sourcePath, sheet_name: sheet }),
      })
      setInputColumns(result.columns)
      let found = {}
      try {
        found = (await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/match-columns`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: sourcePath, sheet_name: sheet }),
        })).suggestions || {}
      } catch (err) {
        found = {}
      }
      setSuggestions(found)
      setMapping(Object.fromEntries(workflow.expected_columns.map(column => [
        column, result.columns.includes(column) ? column : '',
      ])))
      setDismissed({})
      setAcceptFailures(false)
  }

  async function saveQualityVersion() {
    setBusy(true)
    setError('')
    try {
      const sheetRules = new Map()
      const mainRules = []
      for (const { sheet_name, ...rule } of draftRules) {
        if (!sheet_name) mainRules.push(rule)
        else sheetRules.set(sheet_name, [...(sheetRules.get(sheet_name) || []), rule])
      }

      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/save-quality-version`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
          rules: mainRules, sheet_rules: Array.from(sheetRules, ([sheet_name, rules]) => ({ sheet_name, rules })),
          source_path: uploadedPath && sheetName && sheets.length ? uploadedPath : null, main_sheet_name: sheetName || null,
        }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setScheduleHint('The data-quality rules were saved as a new draft. Approve this version before using it.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveBranchVersion() {
    setBusy(true)
    setError('')
    try {
      let graph
      try { graph = JSON.parse(graphText) } catch { throw new Error('Branch definition must be valid JSON.') }
      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/save-branch-version`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ graph }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setScheduleHint('The branch definition was saved as a new draft. Review and approve it before use.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveFinancialMatch(remove = false) {
    setBusy(true)
    setError('')
    try {
      if (!remove && (!matchLeftAmount.trim() || !matchRightAmount.trim() || !matchTolerance.trim())) {
        throw new Error('Choose both amount columns and a tolerance.')
      }
      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/save-financial-match-version`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stage: Number(matchStage), rule: remove ? null : {
          left_amount: matchLeftAmount, right_amount: matchRightAmount,
          tolerance: matchTolerance.trim(), severity: matchSeverity,
        } }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setScheduleHint('The financial matching change was saved as a new draft. Approve it before use.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function addQualityRule() {
    const needsColumn = !['min_rows', 'max_rows'].includes(ruleType)
    if (needsColumn && !ruleColumn.trim()) { setError('Enter the output column the rule checks.'); return }
    const rule = { type: ruleType, severity: ruleSeverity }
    if (ruleSheet) rule.sheet_name = ruleSheet
    if (needsColumn) rule.column = ruleColumn.trim()
    const financial = ['column_compare', 'total_matches'].includes(ruleType)
    if (needsColumn && !financial && ruleThreshold.trim()) {
      const percent = Number(ruleThreshold)
      if (!Number.isFinite(percent) || percent < 0 || percent > 100) { setError('Enter a failure threshold between 0 and 100 percent.'); return }
      rule.max_failure_percent = ruleThreshold.trim()
    }
    if (needsColumn && !financial && ruleFormulaPolicy !== 'legacy') rule.formula_policy = ruleFormulaPolicy
    if (ruleType === 'min_rows' || ruleType === 'max_rows') {
      const value = Number(ruleValue)
      if (!Number.isInteger(value) || value < 0) { setError('Enter a whole number of rows.'); return }
      rule.value = value
    } else if (ruleType === 'allowed_values') {
      rule.values = ruleValue.split(',').map(item => item.trim()).filter(Boolean)
      if (!rule.values.length) { setError('Enter the allowed values, separated by commas.'); return }
    } else if (ruleType === 'number_range') {
      if (ruleMin.trim()) rule.min = ruleMin.trim()
      if (ruleMax.trim()) rule.max = ruleMax.trim()
      if (!('min' in rule) && !('max' in rule)) { setError('Enter a minimum or maximum.'); return }
    } else if (ruleType === 'date_range') {
      rule.format = ruleDateFormat
      if (ruleMin.trim()) rule.min = ruleMin.trim()
      if (ruleMax.trim()) rule.max = ruleMax.trim()
    } else if (financial) {
      if (!ruleTolerance.trim()) { setError('Enter a nonnegative tolerance.'); return }
      rule.tolerance = ruleTolerance.trim()
      if (ruleType === 'column_compare' || ruleTotalMode === 'column') {
        if (!ruleOtherColumn.trim() || ruleOtherColumn.trim() === ruleColumn.trim()) { setError('Choose a different comparison column.'); return }
        rule.other_column = ruleOtherColumn.trim()
      } else {
        if (!ruleValue.trim()) { setError('Enter the expected total.'); return }
        rule.expected = ruleValue.trim()
      }
      if (ruleType === 'column_compare') rule.operator = ruleComparison
    }
    setError('')
    setDraftRules(current => [...current, rule])
  }

  async function prepare() {
    setError('')
    setReview(null)
    setCompletedRunContext('')
    setBusy(true)
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/review`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_path: uploadedPath, column_mapping: mapping, sheet_name: sheetName || null,
          join: joinEnabled ? { source_path: joinPath, left_key: leftKey, right_key: rightKey, join_type: joinType, sheet_name: joinSheet || null } : null,
          additional_joins: joinEnabled ? additionalJoins.map(stage => ({
            source_path: stage.path, left_key: stage.leftKey, right_key: stage.rightKey, join_type: stage.joinType, sheet_name: stage.sheetName || null,
          })) : [],
        }),
      })
      setReview(result)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function uploadJoinFile() {
    setError('')
    setReview(null)
    setJoinPath('')
    setJoinColumns([])
    setJoinSheets([])
    setJoinSheet('')
    setRightKey(workflow?.join_template?.right_key || '')
    setBusy(true)
    try {
      const uploaded = await uploadInput(joinFile)
      let sheet = null
      setJoinPath(uploaded.source_path)
      if (joinFile.name.toLowerCase().endsWith('.xlsx')) {
        const available = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/sheets`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: uploaded.source_path }),
        })
        setJoinSheets(available.sheets)
        if (available.sheets.length !== 1) return
        sheet = available.sheets[0]
        setJoinSheet(sheet)
      }
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/columns`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: uploaded.source_path, sheet_name: sheet }),
      })
      setJoinColumns(result.columns)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function applyJoinTemplate(item) {
    setMatchStage('1')
    setMatchLeftAmount('')
    setMatchRightAmount('')
    setMatchTolerance('0')
    setMatchSeverity('block')
    const template = item?.join_template
    setEditJoins(false)
    setJoinEnabled(Boolean(template))
    setLeftKey(template?.left_key || '')
    setRightKey(template?.right_key || '')
    setJoinType(template?.join_type || 'left')
    setJoinInputWorkflow(template?.input_workflow?.id || '')
    setJoinFile(null)
    setJoinPath('')
    setJoinColumns([])
    setJoinSheets([])
    setJoinSheet('')
    setAdditionalJoins((item?.additional_join_templates || []).map(stage => ({
      file: null, path: '', columns: [], sheets: [], sheetName: '', leftKey: stage.left_key, rightKey: stage.right_key, joinType: stage.join_type, inputWorkflow: stage.input_workflow?.id || '',
    })))
  }

  function updateAdditionalJoin(index, changes) {
    setAdditionalJoins(current => current.map((stage, position) => position === index ? { ...stage, ...changes } : stage))
    setReview(null)
  }

  async function uploadAdditionalJoin(index) {
    setError('')
    updateAdditionalJoin(index, { path: '', columns: [] })
    setBusy(true)
    try {
      const uploaded = await uploadInput(additionalJoins[index].file)
      let sheet = null
      if (additionalJoins[index].file.name.toLowerCase().endsWith('.xlsx')) {
        const available = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/sheets`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: uploaded.source_path }),
        })
        updateAdditionalJoin(index, { path: uploaded.source_path, sheets: available.sheets })
        if (available.sheets.length !== 1) return
        sheet = available.sheets[0]
      }
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/columns`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: uploaded.source_path, sheet_name: sheet }),
      })
      updateAdditionalJoin(index, { path: uploaded.source_path, columns: result.columns, sheetName: sheet || '' })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveJoinVersion() {
    setBusy(true)
    setError('')
    try {
      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/save-join-version`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_path: joinPath, left_key: leftKey, right_key: rightKey, join_type: joinType, sheet_name: joinSheet || null,
          input_workflow_id: joinInputWorkflow || null,
          additional_joins: additionalJoins.map(stage => ({
            source_path: stage.path, left_key: stage.leftKey, right_key: stage.rightKey, join_type: stage.joinType, sheet_name: stage.sheetName || null,
            input_workflow_id: stage.inputWorkflow || null,
          })),
        }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setScheduleHint('The joins were saved as a new draft. Approve this version before using it.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveTransformVersion(step, stage) {
    setBusy(true)
    setError('')
    try {
      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/save-transform-version`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ step, stage }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setTransformSuggestions([])
      setScheduleHint('The transformation was saved as a new draft. Approve this version before using it.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function saveBuiltTransform() {
    try {
      saveTransformVersion(buildTransformStep(transform), transform.stage)
    } catch (err) {
      setError(err.message)
    }
  }

  async function loadTransformSuggestions() {
    if (!uploadedPath) { setTransformNote('Choose a file in Run a workflow first; suggestions are based on its structure.'); return }
    setBusy(true)
    setError('')
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/suggest-transforms`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: uploadedPath, sheet_name: sheetName || null, column_mapping: Object.fromEntries(Object.entries(mapping).filter(([, value]) => value)) }),
      })
      setTransformSuggestions(result.suggestions)
      setTransformNote(result.note || (result.suggestions.length ? '' : 'No suggestions for this file.'))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveStructuralVersion() {
    setBusy(true)
    setError('')
    try {
      let step
      if (structuralAction === 'delete_row' || structuralAction === 'insert_row') {
        const row = Number(structuralRow)
        if (!Number.isInteger(row) || row < 2 || row > 100002) throw new Error('Choose a valid row number of at least 2.')
        step = { action: structuralAction, column: null, params: { row } }
      } else if (structuralAction === 'insert_column') {
        const position = Number(structuralPosition)
        if (!Number.isInteger(position) || position < 1 || !structuralColumn.trim()) throw new Error('Enter a column position and unique header.')
        step = { action: 'insert_column', column: null, params: { position, new_name: structuralColumn } }
      } else if (structuralAction === 'delete_rows_where') {
        if (!structuralColumn.trim()) throw new Error('Enter a column name.')
        step = { action: 'delete_rows_where', column: structuralColumn, params: { equals: structuralValue } }
      } else {
        if (!structuralColumn.trim()) throw new Error('Enter a column name.')
        step = { action: 'drop_column', column: structuralColumn, params: {} }
      }
      const path = structuralSheet ? 'save-sheet-version' : 'save-structural-version'
      const saved = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(structuralSheet ? { step, source_path: uploadedPath, sheet_name: structuralSheet } : { step }),
      })
      await refresh()
      setDraftBases(current => ({ ...current, [saved.workflow.id]: selected }))
      setSelected(saved.workflow.id)
      applyJoinTemplate(saved.workflow)
      setReview(null)
      setUploadedPath('')
      setInputColumns([])
      setStructuralSheet('')
      setScheduleHint('The edit was saved as a new draft. Approve this version before using it.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function run() {
    setError('')
    setBusy(true)
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ review_token: review.review_token, confirm: true, accept_quality_failures: acceptFailures }),
      })
      setReview(null)
      setAcceptFailures(false)
      await refresh()
      if (result.run?.status === 'completed') setCompletedRunContext(runContext)
    } catch (err) {
      setError(err.message)
      try { await refresh() } catch (refreshError) {
        setError(`${err.message} History could not be refreshed: ${refreshError.message}`)
      }
    } finally {
      setBusy(false)
    }
  }

  async function saveVersion() {
    setBusy(true)
    setError('')
    try {
      const saved = await onSaveVersion(workflow)
      await refresh()
      setDraftBases(current => ({ ...current, [saved.id]: selected }))
      setSelected(saved.id)
      applyJoinTemplate(saved)
      setReview(null)
      setUploadedPath('')
      setApproveChecked(false)
      setArchiveChecked(false)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function approveVersion() {
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      await refresh()
      setApproveChecked(false)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function toggleArchive() {
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/archive`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ archive: workflow.status !== 'archived', confirm: true }),
      })
      setReview(null)
      setUploadedPath('')
      setArchiveChecked(false)
      await refresh()
      if (workflow.status !== 'archived' && !showArchived) setSelected('')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function deleteArchivedVersion() {
    if (!window.confirm(`Permanently delete ${workflow.name}, version ${workflow.version}? This cannot be undone. Run history and outputs are retained.`)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/delete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      setSelected('')
      setReview(null)
      setUploadedPath('')
      setDeleteChecked(false)
      await refresh()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function deleteRun(run) {
    if (!window.confirm(`Permanently delete this ${run.workflow_name} run and its vault output? This cannot be undone. It will no longer be available for downloads or comparisons and may change future comparison baselines. Schedule results and other runs may still refer to it. Downloads, delivered files, backups and filesystem remnants are not erased.`)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history/${encodeURIComponent(run.id)}/delete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      if (comparePrevious === run.id || compareCurrent === run.id) {
        if (comparePrevious === run.id) setComparePrevious('')
        if (compareCurrent === run.id) setCompareCurrent('')
        setCompareOutput('')
        setCompareKey('')
        setCompareColumns([])
        setValueComparison(null)
      }
      setHistory(current => current.filter(item => item.id !== run.id))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function encryptedOutput(path, branch) {
    if (password.length < 20 || password !== confirmation) {
      setError('Enter matching ZIP passphrases of at least 20 characters.')
      return
    }
    try {
      await downloadEncrypted(branch || { path }, password, request)
    } catch (err) {
      setError(err.message)
    }
  }

  async function saveOutputAs(url, filename) {
    setError('')
    try {
      await saveResponseAsFile(request, url, filename)
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err.message || String(err))
    }
  }

  async function saveOutputToFolder(url, filename) {
    setBusy(true)
    setError('')
    setDeliveryStatus('')
    try {
      if (!window.confirm('Save a plaintext copy outside the encrypted account vault? The chosen folder may be synced or backed up by other software.')) return
      const savedName = await saveResponseToDirectory(request, url, filename)
      setDeliveryStatus(`Saved an unencrypted copy to the chosen folder as ${savedName}.`)
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function saveLocalOutput(run) {
    setBusy(true)
    setError('')
    setDeliveryStatus('')
    try {
      if (window.__FALCONBROOM_REMOTE_ACTIVE || !window.__TAURI_INTERNALS__) {
        throw new Error('Local delivery requires the local desktop app.')
      }
      const control = window.__FALCONBROOM_CONTROL_URL && new URL(window.__FALCONBROOM_CONTROL_URL)
      if (!control || control.protocol !== 'http:' || control.hostname !== '127.0.0.1' || new URL(BACKEND).origin !== control.origin) {
        throw new Error('Local delivery requires the local desktop backend.')
      }
      const folder = await window.__TAURI_INTERNALS__.invoke('choose_workflow_folder')
      if (!folder) return
      const { identity } = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/delivery/inspect-folder`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_folder: folder }),
      })
      if (!window.confirm(`Save an unencrypted copy to this folder?\n\n${folder}\nVolume: ${identity.volume}\nFolder ID: ${identity.file_id}`)) return
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history/${encodeURIComponent(run.id)}/deliver-local`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_folder: folder, output_folder_identity: identity, confirm: true }),
      })
      setDeliveryStatus(`Saved unencrypted output to ${result.path}`)
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function inspectCleanup() {
    setBusy(true)
    setError('')
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/cleanup/inspect`, { method: 'POST' })
      setCleanupCandidates(result.candidates)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function removeCleanup(item) {
    const message = item.kind === 'bundle'
      ? `Permanently remove this incomplete encrypted run bundle? Its run history will remain.\n\n${item.name}`
      : item.state === 'missing'
      ? `Forget the cleanup record for the missing temporary file?\n\n${item.folder}\\${item.name}`
      : `Permanently remove this incomplete temporary file?\n\n${item.folder}\\${item.name}\n\nIt may contain plaintext.`
    if (!window.confirm(message)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/cleanup/remove`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cleanup_id: item.id, file_identity: item.file_identity, folder_identity: item.folder_identity || null, confirm: true }),
      })
      setCleanupCandidates(current => current.filter(candidate => candidate.id !== item.id))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function createReminder() {
    setBusy(true)
    setError('')
    try {
      const due = new Date(firstDue)
      if (!firstDue || Number.isNaN(due.getTime())) throw new Error('Choose a valid first reminder time.')
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/schedules`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          workflow_id: selected, input_kind: scheduleKind,
          input_path: scheduleKind === 'folder' ? folder : uploadedPath,
          first_due: due.toISOString(), interval_days: Number(intervalDays),
        }),
      })
      await refresh()
      onSchedulesChanged()
      setFirstDue('')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function changeReminder(schedule, action) {
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/schedules/${encodeURIComponent(schedule.id)}/${action}`, { method: 'POST' })
      await refresh()
      onSchedulesChanged()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function openReminder(schedule) {
    setSelected(schedule.workflow_id)
    setReview(null)
    setUploadedPath('')
    setSheets([])
    setSheetName('')
    setStructuralSheet('')
    setFile(null)
    setInputColumns([])
    setMapping({})
    setError('')
    const selectedWorkflow = workflows.find(item => item.id === schedule.workflow_id)
    applyJoinTemplate(selectedWorkflow)
    if (!selectedWorkflow || selectedWorkflow.status !== 'approved') {
      setScheduleHint('This workflow version is unavailable or not approved. Restore or approve it before reviewing a run.')
      return
    }
    if (schedule.input_kind === 'folder') {
      setScheduleHint(`Choose a CSV or supported XLSX file from ${schedule.input_path} above, then upload and review it. The folder is not scanned automatically.`)
      return
    }
    setScheduleHint('The saved vault input is selected. Match its columns and review it before running.')
    setBusy(true)
    try {
      let chosen = null
      if (schedule.input_path.toLowerCase().endsWith('.xlsx')) {
        const available = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(schedule.workflow_id)}/sheets`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source_path: schedule.input_path }),
        })
        setSheets(available.sheets)
        chosen = available.sheets.includes(selectedWorkflow.sheet_name) ? selectedWorkflow.sheet_name : available.sheets.length === 1 ? available.sheets[0] : ''
        setSheetName(chosen)
        setUploadedPath(schedule.input_path)
        if (!chosen) return
      }
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(schedule.workflow_id)}/columns`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_path: schedule.input_path, sheet_name: chosen }),
      })
      setUploadedPath(schedule.input_path)
      setInputColumns(result.columns)
      setMapping(Object.fromEntries(selectedWorkflow.expected_columns.map(column => [
        column, result.columns.includes(column) ? column : '',
      ])))
    } catch (err) {
      setError(err.message)
      setScheduleHint('')
    } finally {
      setBusy(false)
    }
  }

  const reviewHeadingRef = useRef(null)
  useEffect(() => {
    if (review) reviewHeadingRef.current?.focus()
  }, [review])

  const workflow = workflows.find(item => item.id === selected)
  useEffect(() => {
    setGraphText(JSON.stringify(workflow?.branch_graph || { nodes: [], outputs: [{ name: 'result', node: 'result', rules: [] }] }, null, 2))
  }, [selected])
  const joinsLocked = Boolean(workflow?.join_template) && !editJoins
  const inputWorkflows = workflows.filter(item => item.status === 'approved' && !item.join_template &&
    !item.branch_graph && !item.post_steps?.length && !item.sheet_steps?.length && !item.quality_rules?.length && !item.sheet_quality_rules?.length && !item.steps.some(step => step.action === 'pivot'))
  const joinsReady = joinPath && leftKey && rightKey && (joinInputWorkflow || joinColumns.includes(rightKey)) &&
    additionalJoins.every(stage => stage.path && stage.leftKey && stage.rightKey && (stage.inputWorkflow || stage.columns.includes(stage.rightKey)))
  const pendingInputWorkflows = !joinsLocked && (joinInputWorkflow || additionalJoins.some(stage => stage.inputWorkflow))
  const runContext = JSON.stringify([selected, uploadedPath, sheetName, mapping, joinEnabled, joinPath, joinSheet, leftKey, rightKey, joinType, additionalJoins, editJoins, joinInputWorkflow])
  const progress = workflowRunProgress({
    workflow, fileChosen: Boolean(file), uploaded: Boolean(uploadedPath), columnsLoaded: inputColumns.length > 0,
    mappingComplete: Boolean(workflow) && workflow.expected_columns.every(column => Boolean(mapping[column])),
    joinsReady: !joinEnabled || Boolean(joinsReady), editingJoins: editJoins,
    pendingInputWorkflows: Boolean(pendingInputWorkflows), review, acceptFailures,
    completed: Boolean(completedRunContext) && completedRunContext === runContext,
  })
  const groups = groupWorkflowVersions(workflows, showArchived)
  const currentGroup = groups.find(group => group.versions.some(item => item.id === selected))
  const comparisonVersions = workflow?.status === 'draft' && workflow.family_id
    ? workflows.filter(item => item.family_id === workflow.family_id && item.id !== workflow.id)
      .sort((a, b) => b.version - a.version)
    : []
  const stepLabels = ['Choose a workflow', 'Upload and match', 'Review and run', 'Find your output']
  const stepTargets = ['workflow-choose', 'workflow-upload', 'workflow-review', 'workflow-history']
  const uploadHelp = busy ? 'An action is in progress.' : !selected || workflow?.status !== 'approved'
    ? 'Select an approved workflow version first.' : !file ? 'Choose a data file first.' : ''
  const validationHelp = busy ? 'An action is in progress.' : editJoins
    ? 'Save or cancel join edits before validating.'
    : workflow?.expected_columns.some(column => !mapping[column])
      ? 'Match every required workflow column before validation.'
      : joinEnabled && !joinsReady ? 'Upload and configure each join input before validation.'
        : joinEnabled && pendingInputWorkflows ? 'Save and approve the join version to use the chosen input cleaning.' : ''
  function chooseWorkflow(id) {
    if (id === selected) return
    setSelected(id)
    applyJoinTemplate(workflows.find(item => item.id === id))
    setReview(null)
    setUploadedPath('')
    setSheets([])
    setSheetName('')
    setStructuralSheet('')
    setBaselinePath('')
    setBaselineFile(null)
    setBaselineSheets([])
    setBaselineSheet('')
    setInputProfile(null)
    setInputColumns([])
    setScheduleHint('')
    setApproveChecked(false)
    setArchiveChecked(false)
    setDeleteChecked(false)
    setCompletedRunContext('')
  }
  return <div className="tab-stack tab-panel workflow-page">
    <div className="workflow-next-action" role="status"><strong>Next action:</strong> {progress.action}
      {' '}<a href={`#${stepTargets[progress.step - 1]}`}>Go to current step</a>
    </div>
    <nav className="workflow-nav" aria-label="Workflow sections">
      <a href="#workflow-run">Run</a>
      <a href="#workflow-review">Review</a>
      <a href="#workflow-history">History &amp; export</a>
      <a href="#workflow-reminders">Reminders</a>
      <a href="#workflow-operations">Operations overview</a>
      <a href="#workflow-automatic">Automatic schedules</a>
    </nav>
    <section className="card workflow-run" id="workflow-run">
      <div className="card-header">
        <span className="eyebrow">Workflows</span>
        <h2>Run a saved workflow</h2>
        <p>Choose an approved workflow, upload and match your file, then review the results before running.</p>
      </div>
      <ol className="workflow-steps" aria-label="Steps to run a workflow">
        {stepLabels.map((label, index) => <li key={label} className={progress.step === index + 1 ? 'is-current' : ''}
          aria-current={progress.step === index + 1 ? 'step' : undefined}>
          <a href={`#${stepTargets[index]}`}><span>{index + 1}</span> <div>{label}{progress.step === index + 1 && <small>Current step</small>}</div></a>
        </li>)}
      </ol>
      <details className="workflow-details">
        <summary>Supported files and workbook limitations</summary>
        <p>Beta: use synthetic or non-sensitive data. CSV, TSV, flat JSON and supported Parquet inputs use text values and produce CSV output. XLSX supports selected sheets with typed cells, plain shared strings and ordinary formulas; rich text, special formulas and advanced features are rejected. Structural edits affect the selected sheet and reject frozen panes and custom column formatting when columns move. References across sheets are updated only for a supported subset; unsafe formulas or references to deleted cells are rejected.</p>
        <p>XLSX output retains workbook metadata; review it before sharing.</p>
      </details>
      <h3 id="workflow-choose" tabIndex={-1}>1. Choose a workflow</h3>
      <label><input type="checkbox" checked={showArchived} disabled={busy} onChange={event => {
        const show = event.target.checked
        setShowArchived(show)
        if (!show && workflow?.status === 'archived') {
          setSelected('')
          setReview(null)
          setUploadedPath('')
          setDeleteChecked(false)
        }
      }} /> Show archived versions</label>
      <label htmlFor="reusable-workflow">Workflow</label>
      <select id="reusable-workflow" value={selected} disabled={busy} onChange={event => chooseWorkflow(event.target.value)}>
        <option value="">Select a workflow</option>
        {groups.map(group => <optgroup key={group.id} label={group.name}>
          {group.versions.map(item => <option key={item.id} value={item.id}>{item.name} (version {item.version}, {item.status})</option>)}
        </optgroup>)}
      </select>
      {!workflows.length && <p>No workflows yet. In Source, save a blank workflow from an uploaded file or save a supported recipe as a workflow.</p>}
      {currentGroup && <div className="workflow-family-versions" aria-label="Versions in the selected workflow family">
        <strong>Versions in this family</strong>
        <div>{currentGroup.versions.map(item => <button key={item.id} type="button" disabled={busy}
          aria-pressed={item.id === selected} onClick={() => chooseWorkflow(item.id)}>
          <span>Version {item.version}{item.name !== currentGroup.name ? ` · ${item.name}` : ''}</span>
          <span className={`workflow-status workflow-status-${item.status}`}>{item.status}</span>
        </button>)}</div>
      </div>}
      {workflow && <div className="workflow-version">
        <div className="workflow-version-heading">
          <strong>{workflow.name} · version {workflow.version}</strong>
          <span className={`workflow-status workflow-status-${workflow.status}`}>{workflow.status}</span>
        </div>
        {workflow.status === 'draft' && <p className="workflow-guidance">This version is a draft and cannot run yet. Inspect its steps and, when ready, confirm approval below.</p>}
        {workflow.status === 'archived' && <p className="workflow-guidance">This version is archived. Restore it below before running it.</p>}
        {workflow.status === 'approved' && <p className="workflow-guidance">This version is approved. Upload a file below, or inspect its configuration and create a new draft.</p>}
        {workflow.status === 'approved' && <ApprovedWorkflowSummary workflow={workflow} />}
        {workflow.status === 'draft' && <DraftVersionComparison key={workflow.id} workflow={workflow} versions={comparisonVersions} sessionBaseId={draftBases[workflow.id]} />}
        <details className="workflow-details workflow-editor">
          <summary>Inspect steps, joins, branches and editing options</summary>
        {workflow.branch_graph && <p>Named CSV outputs: {workflow.branch_graph.outputs.map(output => output.name).join(', ')}.</p>}
        {workflow.status === 'approved' && <details>
          <summary>Configure branches and named outputs</summary>
          <BranchGraphEditor graphText={graphText} setGraphText={setGraphText} workflow={workflow} disabled={busy} />
          <details><summary>Advanced JSON editor</summary>
          <p>Define nodes in execution order. Each transform references an earlier stage using input and a step; joins reference earlier stages using left, right, left_key, right_key and join_type. Available starting stages are main, result, and any saved input2, join1, input3, join2, etc. Each output specifies name, node and rules. Pivots are not supported in branches. Outputs are CSV; workbook formulas and formatting are not preserved.</p>
          <p>For example, a node can be {'{"id":"subset","type":"transform","input":"main","step":{"action":"filter_rows","column":"Name","params":{"op":"equals","mode":"keep","value":"Alice"}}}'}. Use result or subset as an output node. Quality rules use the same structure as saved workflow rules.</p>
          <p>To rejoin branches, a node can be {'{"id":"combined","type":"join","left":"subset","right":"result","left_key":"ID","right_key":"ID","join_type":"left"}'}. An output can be {'{"name":"report","node":"combined","rules":[{"type":"min_rows","severity":"block","value":1}]}'}. Names use letters, numbers, underscores or hyphens and begin with a letter.</p>
          <label>Branch definition <textarea rows="16" value={graphText} disabled={busy} onChange={event => setGraphText(event.target.value)} /></label>
          </details>
          {error && <p role="alert">{error}</p>}
          <button disabled={busy} onClick={saveBranchVersion}>Save as new draft version</button>
        </details>}
        <p>Required columns: {workflow.expected_columns.join(', ')}</p>
        {workflow.join_template && <p>Saved join: {workflow.join_template.left_key} to second input {workflow.join_template.right_key} ({workflow.join_template.join_type}). Required second-input columns: {workflow.join_template.expected_columns.join(', ')}.</p>}
        {workflow.join_template?.input_workflow && <p>Input 2 cleaning: {workflow.join_template.input_workflow.name}, version {workflow.join_template.input_workflow.version} (saved snapshot).</p>}
        {(workflow.additional_join_templates || []).map((stage, index) => <p key={index}>Saved join {index + 2}: {stage.left_key} to input {index + 3} {stage.right_key} ({stage.join_type}). Required columns: {stage.expected_columns.join(', ')}.</p>)}
        {(workflow.additional_join_templates || []).map((stage, index) => stage.input_workflow && <p key={`clean-${index}`}>Input {index + 3} cleaning: {stage.input_workflow.name}, version {stage.input_workflow.version} (saved snapshot).</p>)}
        {(workflow.financial_matches || []).map(item => <p key={item.stage}>
          Join {item.stage} financial match: {item.rule.left_amount} against {item.rule.right_amount}; tolerance {item.rule.tolerance}; {item.rule.severity}.
        </p>)}
        {workflow.status === 'approved' && workflow.join_template && <details>
          <summary>Financial matching for a new version</summary>
          <p>Match the saved join keys exactly and compare amounts in the same currency or unit. Missing or duplicate keys, invalid amounts and differences are reported. The existing join still rejects duplicate right-side keys even if the check is set to warn.</p>
          <label>Saved join <select value={matchStage} disabled={busy} onChange={event => setMatchStage(event.target.value)}>
            {[workflow.join_template, ...(workflow.additional_join_templates || [])].map((stage, index) =>
              <option key={index} value={index + 1}>Join {index + 1}: {stage.left_key} to {stage.right_key}</option>)}
          </select></label>
          <label>Amount column before this join <input value={matchLeftAmount} disabled={busy} onChange={event => setMatchLeftAmount(event.target.value)} /></label>
          <label>Amount column in the joined input <input value={matchRightAmount} disabled={busy} onChange={event => setMatchRightAmount(event.target.value)} /></label>
          <label>Allowed difference <input value={matchTolerance} disabled={busy} onChange={event => setMatchTolerance(event.target.value)} /></label>
          <label>If it fails <select value={matchSeverity} disabled={busy} onChange={event => setMatchSeverity(event.target.value)}>
            <option value="block">Block unless manually overridden</option><option value="warn">Warn only</option>
          </select></label>
          <button disabled={busy} onClick={() => saveFinancialMatch()}>Save or replace check in a new draft</button>
          {(workflow.financial_matches || []).some(item => item.stage === Number(matchStage)) && <button disabled={busy} onClick={() => saveFinancialMatch(true)}>Remove this check in a new draft</button>}
        </details>}
        {workflow.steps.length
          ? <ol>{workflow.steps.map((step, index) => <li key={index}>{describeStep(step)}</li>)}</ol>
          : <p>No initial cleaning steps. Input values pass through before any joins or later steps; output column names follow the selected mappings.</p>}
        {(workflow.post_steps || []).length > 0 && <div>
          <p>After the joins:</p>
          <ol>{workflow.post_steps.map((step, index) => <li key={index}>{describeStep(step)}</li>)}</ol>
        </div>}
        {(workflow.sheet_steps || []).map(item => <div key={item.sheet_name}>
          <p>Additional worksheet: {item.sheet_name}</p>
          <ol>{item.steps.map((step, index) => <li key={index}>{describeStep(step)}</li>)}</ol>
        </div>)}
        {workflow.status === 'approved' && <details>
          <summary>Add a transformation to a new version</summary>
          <p>Filters, replacements, split and merge, calculations, grouping and pivots work on CSV, TSV, JSON and Parquet inputs (not XLSX) and produce CSV output. Nothing is added unless you save it; the new version stays a draft until you approve it. A pivot must be the last step, and its columns come from your data, so quality rules can only use its row columns. Separate several column names with commas.</p>
          <label>Transformation <select value={transform.action} disabled={busy} onChange={event => setTransform({ ...EMPTY_TRANSFORM, action: event.target.value, stage: transform.stage })}>
            <option value="filter_rows">Filter rows (keep or remove)</option>
            <option value="replace_values">Replace values</option>
            <option value="split_column">Split a column</option>
            <option value="merge_columns">Merge columns</option>
            <option value="calculate">Calculate a new column</option>
            <option value="group_summarize">Group and summarize</option>
            <option value="pivot">Pivot</option>
          </select></label>
          {(workflow.join_template || workflow.additional_join_templates) && <label>Runs <select value={transform.stage} disabled={busy} onChange={event => setTransform({ ...transform, stage: event.target.value })}>
            <option value="main">Before the joins</option>
            <option value="after_joins">After the joins (on the joined result)</option>
          </select></label>}
          {transform.action !== 'calculate' && <label>{['merge_columns', 'group_summarize', 'pivot'].includes(transform.action) ? 'Column names (comma-separated)' : 'Column name'} <input value={transform.column} disabled={busy} onChange={event => setTransform({ ...transform, column: event.target.value })} /></label>}
          {transform.action === 'filter_rows' && <div>
            <label>Mode <select value={transform.mode} disabled={busy} onChange={event => setTransform({ ...transform, mode: event.target.value })}><option value="keep">Keep matching rows</option><option value="remove">Remove matching rows</option></select></label>
            <label>Condition <select value={transform.op} disabled={busy} onChange={event => setTransform({ ...transform, op: event.target.value })}>{TRANSFORM_OPS.map(op => <option key={op} value={op}>{op.replaceAll('_', ' ')}</option>)}</select></label>
            {!['is_empty', 'not_empty'].includes(transform.op) && <label>{transform.op === 'in_list' ? 'Values (comma-separated)' : 'Value'} <input value={transform.value} disabled={busy} onChange={event => setTransform({ ...transform, value: event.target.value })} /></label>}
            <label><input type="checkbox" checked={transform.ignoreCase} disabled={busy} onChange={event => setTransform({ ...transform, ignoreCase: event.target.checked })} /> Ignore upper/lower case</label>
          </div>}
          {transform.action === 'replace_values' && <div>
            <label>Find <input value={transform.find} disabled={busy} onChange={event => setTransform({ ...transform, find: event.target.value })} /></label>
            <label>Replace with <input value={transform.replace} disabled={busy} onChange={event => setTransform({ ...transform, replace: event.target.value })} /></label>
            <label>Match <select value={transform.match} disabled={busy} onChange={event => setTransform({ ...transform, match: event.target.value })}><option value="exact">Whole cell (empty find fills blanks)</option><option value="contains">Text inside the cell</option></select></label>
            <label><input type="checkbox" checked={transform.ignoreCase} disabled={busy} onChange={event => setTransform({ ...transform, ignoreCase: event.target.checked })} /> Ignore upper/lower case</label>
          </div>}
          {transform.action === 'split_column' && <div>
            <label>Delimiter <input value={transform.delimiter} maxLength="20" disabled={busy} onChange={event => setTransform({ ...transform, delimiter: event.target.value })} /></label>
            <label>New column names (2 to 10, comma-separated) <input value={transform.names} disabled={busy} onChange={event => setTransform({ ...transform, names: event.target.value })} /></label>
          </div>}
          {transform.action === 'merge_columns' && <div>
            <label>New column name <input value={transform.newName} disabled={busy} onChange={event => setTransform({ ...transform, newName: event.target.value })} /></label>
            <label>Separator <input value={transform.separator} disabled={busy} onChange={event => setTransform({ ...transform, separator: event.target.value })} /></label>
          </div>}
          {transform.action === 'calculate' && <div>
            <label>New column name <input value={transform.newName} disabled={busy} onChange={event => setTransform({ ...transform, newName: event.target.value })} /></label>
            <label>Left column <input value={transform.left} disabled={busy} onChange={event => setTransform({ ...transform, left: event.target.value })} /></label>
            <label>Operation <select value={transform.calcOp} disabled={busy} onChange={event => setTransform({ ...transform, calcOp: event.target.value })}>{['add', 'subtract', 'multiply', 'divide'].map(op => <option key={op} value={op}>{op}</option>)}</select></label>
            <label><input type="checkbox" checked={transform.rightIsColumn} disabled={busy} onChange={event => setTransform({ ...transform, rightIsColumn: event.target.checked })} /> Right side is a column</label>
            <label>{transform.rightIsColumn ? 'Right column' : 'Right number'} <input value={transform.right} disabled={busy} onChange={event => setTransform({ ...transform, right: event.target.value })} /></label>
            <label>Decimal places (optional) <input type="number" min="0" max="10" value={transform.decimals} disabled={busy} onChange={event => setTransform({ ...transform, decimals: event.target.value })} /></label>
          </div>}
          {(transform.action === 'group_summarize' || transform.action === 'pivot') && <div>
            {transform.action === 'pivot' && <label>Column whose values become headers <input value={transform.pivotColumn} disabled={busy} onChange={event => setTransform({ ...transform, pivotColumn: event.target.value })} /></label>}
            <label>Summary <select value={transform.fn} disabled={busy} onChange={event => setTransform({ ...transform, fn: event.target.value })}>{['count', 'sum', 'average', 'min', 'max'].map(fn => <option key={fn} value={fn}>{fn}</option>)}</select></label>
            {transform.fn !== 'count' && <label>Column to summarize <input value={transform.measure} disabled={busy} onChange={event => setTransform({ ...transform, measure: event.target.value })} /></label>}
            {transform.action === 'group_summarize' && transform.fn !== 'count' && <label>Result column name <input value={transform.newName} disabled={busy} onChange={event => setTransform({ ...transform, newName: event.target.value })} /></label>}
          </div>}
          <button disabled={busy} onClick={saveBuiltTransform}>Save transformation as a new draft version</button>
          <details>
            <summary>Advanced Source-compatible transformation</summary>
            <p>Enter one JSON step for regex_replace, map, cast, impute or conditional. Supported XLSX and tabular inputs are accepted. Casts stop on invalid values. XLSX operations cannot use formula cells; native numerical results follow Excel's 15-digit precision. Imputation uses empty values and explicitly listed markers; some strategies can leave gaps. Review conditions and results before approving and running. See the workflow documentation for limits.</p>
            <label>Transformation step JSON <textarea rows="5" value={advancedTransform} disabled={busy} onChange={event => setAdvancedTransform(event.target.value)} placeholder={'{"action":"cast","column":"amount","params":{"to":"float"}}'} /></label>
            <button disabled={busy || !advancedTransform.trim()} onClick={() => {
              try {
                const step = JSON.parse(advancedTransform)
                if (!step || Array.isArray(step) || typeof step !== 'object' || !['regex_replace', 'map', 'cast', 'impute', 'conditional'].includes(step.action)) {
                  throw new Error('Enter one supported advanced transformation step.')
                }
                saveTransformVersion(step, transform.stage)
              } catch (err) {
                setError(err.message)
              }
            }}>Save advanced step as a new draft version</button>
          </details>
          <h4>Suggestions</h4>
          <p>Suggestions inspect sampled values locally and show counts and column names, not cell values. Each is optional; nothing changes unless you click Add. Check that the proposed operation is appropriate for your data.</p>
          <button disabled={busy} onClick={loadTransformSuggestions}>Suggest transformations for the chosen file</button>
          {transformNote && <p>{transformNote}</p>}
          <ul>{transformSuggestions.map(item => <li key={item.id}>
            <strong>{item.title}</strong> — {item.reason}{' '}
            <button disabled={busy} onClick={() => saveTransformVersion(item.step, 'main')}>Add as a new draft version</button>
            <button disabled={busy} onClick={() => setTransformSuggestions(current => current.filter(other => other.id !== item.id))}>Dismiss</button>
          </li>)}</ul>
        </details>}
        <button disabled={busy} onClick={saveVersion}>Save current Source recipe as a new version</button>
        {workflow.status === 'approved' && <details>
          <summary>Add a structural edit to a new version</summary>
          <p>Edits run after the steps above. Row numbers include the header as row 1; column positions start at 1. Positions refer to the current result. Review every run; rows may move when files change. Only limited integer formulas can be calculated locally; structural edits reject formulas whose references cannot be safely adjusted.</p>
          <label>Target <select value={structuralSheet} disabled={busy} onChange={event => setStructuralSheet(event.target.value)}>
            <option value="">Main worksheet or tabular input</option>
            {uploadedPath && sheetName && sheets.filter(sheet => sheet !== sheetName).map(sheet => <option key={sheet} value={sheet}>Additional worksheet: {sheet}</option>)}
          </select></label>
          <p>To add an edit to another worksheet, first upload a supported XLSX file and select the main worksheet below. Each additional sheet is reviewed separately; up to 10 can be selected.</p>
          <label>Edit <select value={structuralAction} disabled={busy} onChange={event => setStructuralAction(event.target.value)}>
            <option value="delete_row">Remove a row by number</option>
            <option value="delete_rows_where">Remove rows matching a value</option>
            <option value="drop_column">Remove a column</option>
            <option value="insert_row">Insert a blank row</option>
            <option value="insert_column">Insert a blank column</option>
          </select></label>
          {(structuralAction === 'delete_row' || structuralAction === 'insert_row')
            ? <label>Row number <input type="number" min="2" max="100001" value={structuralRow} disabled={busy} onChange={event => setStructuralRow(event.target.value)} /></label>
            : <label>{structuralAction === 'insert_column' ? 'New column header' : 'Column name after earlier steps'} <input value={structuralColumn} disabled={busy} onChange={event => setStructuralColumn(event.target.value)} /></label>}
          {structuralAction === 'insert_column' && <label>Column position <input type="number" min="1" max="200" value={structuralPosition} disabled={busy} onChange={event => setStructuralPosition(event.target.value)} /></label>}
          {structuralAction === 'delete_rows_where' && <label>Exact value (case-sensitive; leave blank to match empty cells)
            <input value={structuralValue} maxLength="10000" disabled={busy} onChange={event => setStructuralValue(event.target.value)} />
          </label>}
          <button disabled={busy || (structuralSheet && (!uploadedPath || !sheetName || !sheets.includes(structuralSheet) || structuralSheet === sheetName))} onClick={saveStructuralVersion}>Save edit as a new draft version</button>
        </details>}
        {workflow.status === 'approved' && <details onToggle={event => { if (event.target.open) {
          setDraftRules([...(workflow.quality_rules || []), ...(workflow.sheet_quality_rules || []).flatMap(item => item.rules.map(rule => ({ ...rule, sheet_name: item.sheet_name })))])
          setRuleSheet('')
        } }}>
          <summary>Data-quality rules for a new version</summary>
          <p>Choose the main output or an additional worksheet for each rule. To add a worksheet, upload an XLSX file and select its main sheet below. Additional sheets are checked after workbook edits, before any join; main rules check the final output. Blocking rules stop runs unless manually overridden; warnings are recorded. Findings contain counts and row numbers, not cell values. Existing rules skip formula cells.</p>
          <ul>{draftRules.map((rule, index) => <li key={index}>
            {rule.sheet_name ? `Worksheet ${rule.sheet_name}: ` : 'Main output: '}{describeRule(rule)}{rule.max_failure_percent != null ? `; allowed failure rate ${rule.max_failure_percent}%` : ''}{rule.formula_policy ? `; unavailable formulas: ${rule.formula_policy}` : ''} <button disabled={busy} onClick={() => setDraftRules(current => current.filter((_, position) => position !== index))}>Remove</button>
          </li>)}</ul>
          {!draftRules.length && <p>No rules yet.</p>}
          <label>Rule target <select value={ruleSheet} disabled={busy} onChange={event => setRuleSheet(event.target.value)}>
            <option value="">Main output</option>
            {[...new Set([...(workflow.sheet_quality_rules || []).map(item => item.sheet_name), ...(uploadedPath && sheetName ? sheets.filter(sheet => sheet !== sheetName) : [])])].map(sheet => <option key={sheet} value={sheet}>Additional worksheet: {sheet}</option>)}
          </select></label>
          <label>Rule <select value={ruleType} disabled={busy} onChange={event => setRuleType(event.target.value)}>
            <option value="not_empty">Column has no empty values</option>
            <option value="unique">Column values are unique</option>
            <option value="allowed_values">Column only has allowed values</option>
            <option value="number_range">Column is a number within a range</option>
            <option value="date_range">Column is a valid date, optionally within a range</option>
            <option value="column_compare">Compare two numeric columns in each row</option>
            <option value="total_matches">Reconcile a column total</option>
            <option value="min_rows">Output has at least N rows</option>
            <option value="max_rows">Output has at most N rows</option>
          </select></label>
          {!['min_rows', 'max_rows'].includes(ruleType) && <label>Output column <input value={ruleColumn} list="rule-columns" disabled={busy} onChange={event => setRuleColumn(event.target.value)} /></label>}
          <datalist id="rule-columns">{workflow.expected_columns.map(column => <option key={column} value={column} />)}</datalist>
          {(ruleType === 'min_rows' || ruleType === 'max_rows') && <label>Rows <input type="number" min="0" value={ruleValue} disabled={busy} onChange={event => setRuleValue(event.target.value)} /></label>}
          {ruleType === 'allowed_values' && <label>Allowed values (comma-separated) <input value={ruleValue} disabled={busy} onChange={event => setRuleValue(event.target.value)} /></label>}
          {ruleType === 'number_range' && <div>
            <label>Minimum <input value={ruleMin} disabled={busy} onChange={event => setRuleMin(event.target.value)} /></label>
            <label>Maximum <input value={ruleMax} disabled={busy} onChange={event => setRuleMax(event.target.value)} /></label>
          </div>}
          {ruleType === 'date_range' && <div>
            <label>Date format <select value={ruleDateFormat} disabled={busy} onChange={event => setRuleDateFormat(event.target.value)}>
              <option>YYYY-MM-DD</option><option>MM/DD/YYYY</option><option>DD/MM/YYYY</option>
            </select></label>
            <label>Earliest date (optional) <input value={ruleMin} disabled={busy} onChange={event => setRuleMin(event.target.value)} /></label>
            <label>Latest date (optional) <input value={ruleMax} disabled={busy} onChange={event => setRuleMax(event.target.value)} /></label>
          </div>}
          {ruleType === 'column_compare' && <label>Comparison <select value={ruleComparison} disabled={busy} onChange={event => setRuleComparison(event.target.value)}>
            <option value="equal">Equals</option><option value="at_most">Is at most</option><option value="at_least">Is at least</option>
          </select></label>}
          {ruleType === 'total_matches' && <label>Compare total with <select value={ruleTotalMode} disabled={busy} onChange={event => setRuleTotalMode(event.target.value)}>
            <option value="expected">Expected amount</option><option value="column">Total of another column</option>
          </select></label>}
          {(ruleType === 'column_compare' || (ruleType === 'total_matches' && ruleTotalMode === 'column')) && <label>Other numeric column <input value={ruleOtherColumn} list="rule-columns" disabled={busy} onChange={event => setRuleOtherColumn(event.target.value)} /></label>}
          {ruleType === 'total_matches' && ruleTotalMode === 'expected' && <label>Expected total <input value={ruleValue} disabled={busy} onChange={event => setRuleValue(event.target.value)} /></label>}
          {['column_compare', 'total_matches'].includes(ruleType) && <div>
            <label>Allowed difference <input value={ruleTolerance} disabled={busy} onChange={event => setRuleTolerance(event.target.value)} /></label>
            <p>Use plain numbers in the same currency or unit, with up to six decimal places. Empty, invalid and formula values fail this check rather than being skipped.</p>
          </div>}
          {!['min_rows', 'max_rows', 'column_compare', 'total_matches'].includes(ruleType) && <div>
            <label>Allowed failure percentage (optional, 0–100) <input type="number" min="0" max="100" step="any" value={ruleThreshold} disabled={busy} onChange={event => setRuleThreshold(event.target.value)} /></label>
            <p>A rule fails when its failure percentage exceeds this limit. Empty values are excluded except for the non-empty rule; skipped and uncalculated formulas are excluded.</p>
            <label>Formula values <select value={ruleFormulaPolicy} disabled={busy} onChange={event => setRuleFormulaPolicy(event.target.value)}>
              <option value="legacy">Skip all formulas</option>
              <option value="skip">Check locally calculated results; skip unavailable values</option>
              <option value="warn">Check locally calculated results; warn if unavailable</option>
              <option value="block">Check locally calculated results; stop if unavailable</option>
            </select></label>
          </div>}
          <label>If it fails <select value={ruleSeverity} disabled={busy} onChange={event => setRuleSeverity(event.target.value)}>
            <option value="block">Stop the run unless I choose to continue</option>
            <option value="warn">Warn only</option>
          </select></label>
          <button disabled={busy} onClick={addQualityRule}>Add rule</button>
          <button disabled={busy} onClick={saveQualityVersion}>Save rules as a new draft version</button>
        </details>}
        </details>
        <div className="workflow-tests">
          <WorkflowTestCases key={workflow.id} workflow={workflow} request={request} jsonRequest={jsonRequest} />
        </div>
        <details className="workflow-details">
          <summary>Archive or restore this version</summary>
          <label><input type="checkbox" checked={archiveChecked} onChange={event => setArchiveChecked(event.target.checked)} /> Confirm {workflow.status === 'archived' ? 'restoring' : 'archiving'} this version.</label>
          <button disabled={busy || !archiveChecked} onClick={toggleArchive}>{workflow.status === 'archived' ? 'Restore this version' : 'Archive this version'}</button>
          {!busy && !archiveChecked && <p className="workflow-guidance">Confirm this action before continuing.</p>}
          {workflow.status === 'archived' && <div>
            <p>Permanently delete this version only. Run history, outputs, uploads, other versions and saved join snapshots remain. Remove its reminders and automatic schedules first; delete shared synthetic test cases first if this is the last version. Copies and backups are not removed.</p>
            <label><input type="checkbox" checked={deleteChecked} disabled={busy} onChange={event => setDeleteChecked(event.target.checked)} /> I understand this version will be permanently deleted.</label>
            <button disabled={busy || !deleteChecked} onClick={deleteArchivedVersion}>Permanently delete this version</button>
          </div>}
        </details>
        <p>New versions use the current recipe and source from the Source tab. Older versions remain unchanged.</p>
        {workflow.status === 'draft' && <div className="workflow-approval">
          <h3>Approve this draft</h3>
          <p>Open the inspection options above to review this version before approving it. Approval enables the version for runs.</p>
          <label><input type="checkbox" checked={approveChecked} onChange={event => setApproveChecked(event.target.checked)} /> I reviewed the steps and want to approve this version.</label>
          <button disabled={busy || !approveChecked} onClick={approveVersion}>Approve workflow version</button>
          {!busy && !approveChecked && <p className="workflow-guidance">Review the draft and select the confirmation checkbox to approve it.</p>}
        </div>}
      </div>}
      <h3 id="workflow-upload" tabIndex={-1}>2. Upload and match your data</h3>
      {!selected && <p className="workflow-guidance">Select a workflow above to begin.</p>}
      {workflow?.status === 'draft' && <p className="workflow-guidance">Select an approved version or approve this draft before uploading a file for a run.</p>}
      {workflow?.status === 'archived' && <p className="workflow-guidance">Select an approved version or restore this version before uploading a file for a run.</p>}
      {workflow?.status === 'approved' && !file && <p className="workflow-guidance">Choose a file, then select Upload and match columns.</p>}
      <label htmlFor="reusable-file">New data file</label>
      {scheduleHint && <p role="status">{scheduleHint}</p>}
      <input id="reusable-file" type="file" accept=".csv,.tsv,.xlsx,.json,.parquet" disabled={busy} onChange={event => {
        setFile(event.target.files?.[0] || null)
        setReview(null)
        setUploadedPath('')
        setSheets([])
        setSheetName('')
        setStructuralSheet('')
        setInputColumns([])
        setScheduleHint('')
      }} />
      <div className="button-row">
        <button className="primary" disabled={!selected || workflow?.status !== 'approved' || !file || busy} aria-describedby={uploadHelp ? 'workflow-upload-help' : undefined} onClick={uploadFile}>
          {busy ? 'Working…' : 'Upload and match columns'}
        </button>
      </div>
      {uploadHelp && <p className="workflow-guidance" id="workflow-upload-help">{uploadHelp}</p>}
      {uploadedPath && sheets.length > 0 && <label>Worksheet
        <select value={sheetName} disabled={busy} onChange={async event => {
          const chosen = event.target.value
          setSheetName(chosen)
          setStructuralSheet('')
          setReview(null)
          setInputColumns([])
          setMapping({})
          if (!chosen) return
          setBusy(true)
          setError('')
          try { await loadColumns(uploadedPath, chosen) } catch (err) { setError(err.message) } finally { setBusy(false) }
        }}>
          <option value="">Select a worksheet</option>
          {sheets.map(sheet => <option key={sheet} value={sheet}>{sheet}</option>)}
        </select>
      </label>}
      {uploadedPath && sheets.length > 0 && !sheetName && <p className="workflow-guidance">Select a worksheet to load its columns.</p>}
      {uploadedPath && inputColumns.length > 0 && workflow && <div>
        <h3>Match columns</h3>
        <p>Match each workflow column to a column in your file. Output column names use the workflow names.</p>
        {workflow.expected_columns.map(column => <div key={column}>
          <label>{column}
            <select value={mapping[column] || ''} disabled={busy} onChange={event => {
              setMapping(current => ({ ...current, [column]: event.target.value }))
              setReview(null)
            }}>
              <option value="">Select a column</option>
              {inputColumns.map(input => <option key={input} value={input}>{input}</option>)}
            </select>
          </label>
          {!inputColumns.includes(column) && suggestions[column]?.suggested && !dismissed[column] && mapping[column] !== suggestions[column].suggested
            && <span> Suggestion: <strong>{suggestions[column].suggested}</strong> ({suggestions[column].confidence === 'high' ? 'same name apart from case or punctuation' : 'similar name; please check'}).
              <button disabled={busy} onClick={() => {
                setMapping(current => ({ ...current, [column]: suggestions[column].suggested }))
                setReview(null)
              }}>Accept</button>
              <button disabled={busy} onClick={() => setDismissed(current => ({ ...current, [column]: true }))}>Dismiss</button>
            </span>}
          {!inputColumns.includes(column) && !mapping[column] && !suggestions[column]?.suggested && <span> No close match found; choose the column manually.</span>}
        </div>)}
        <details>
          <summary>Compare input profiles (optional)</summary>
          <p>Choose a baseline file with the original workflow column names. Profiles compare the first 20,000 rows locally without showing cell values. An optional unique key compares all rows and all mapped workflow columns; keys must be nonempty and unique in each file, and compared cells cannot contain formulas. Results are informational and never change mappings or block a run.</p>
          <label>Baseline file <input type="file" accept=".csv,.tsv,.xlsx,.json,.parquet" disabled={busy} onChange={event => {
            setBaselineFile(event.target.files?.[0] || null); setBaselinePath(''); setBaselineSheets([]); setBaselineSheet(''); setInputProfile(null)
          }} /></label>
          <button disabled={busy || !baselineFile} onClick={uploadBaseline}>Upload baseline</button>
          {baselinePath && <p>Baseline uploaded.</p>}
          {baselineSheets.length > 0 && <label>Baseline worksheet <select value={baselineSheet} disabled={busy} onChange={event => setBaselineSheet(event.target.value)}>
            <option value="">Select a worksheet</option>
            {baselineSheets.map(sheet => <option key={sheet} value={sheet}>{sheet}</option>)}
          </select></label>}
          <label>Optional row-comparison key <select value={inputCompareKey} disabled={busy} onChange={event => setInputCompareKey(event.target.value)}>
            <option value="">Do not compare rows by key</option>
            {workflow.expected_columns.map(column => <option key={column} value={column}>{column}</option>)}
          </select></label>
          <button disabled={busy || !baselinePath || (baselineSheets.length > 0 && !baselineSheet) || workflow.expected_columns.some(column => !mapping[column])} onClick={compareInputProfile}>Compare profiles</button>
          {inputProfile && profileContext === currentProfileContext && <div>
            <p>Baseline: {inputProfile.baseline_rows_sampled} rows sampled; current: {inputProfile.current_rows_sampled} rows sampled. Different sample sizes affect counts.</p>
            {!inputProfile.columns.length && <p>No sampled value or count differences in the selected columns.</p>}
            <ul>{inputProfile.columns.map(item => <li key={item.column}>
              {item.column}{item.input_column !== item.column && ` (matched to ${item.input_column})`}: {' '}
              {['empty', 'number', 'text', 'formula'].map(kind => `${kind} ${item.baseline[kind]} → ${item.current[kind]}`).join('; ')}
              {`; distinct nonempty ${item.baseline_distinct} → ${item.current_distinct}; rows with duplicate values ${item.baseline_duplicate_rows} → ${item.current_duplicate_rows}; sampled values ${item.values_changed ? 'changed' : 'unchanged'}`}
              {item.numeric_range_changed != null && `; numeric range ${item.numeric_range_changed ? 'changed' : 'unchanged'}`}
            </li>)}</ul>
            {inputProfile.row_comparison && <p>All rows by key: {inputProfile.row_comparison.added_rows} added; {inputProfile.row_comparison.removed_rows} removed; {inputProfile.row_comparison.changed_rows} changed; {inputProfile.row_comparison.unchanged_rows} unchanged.</p>}
          </div>}
        </details>
        <label><input type="checkbox" checked={joinEnabled} disabled={busy || Boolean(workflow.join_template)} onChange={event => {
          setJoinEnabled(event.target.checked)
          setReview(null)
        }} /> Join another file after cleaning</label>
        {joinEnabled && <div className="workflow-join">
          <h4>Join inputs</h4>
          <p>{workflow.join_template ? 'These joins are saved in the approved workflow version. Upload every additional input for each run.' : 'These joins apply to this run unless saved as a new version.'} Each added file must have unique, non-empty join keys; keys match exactly.</p>
          <div className="workflow-join-summary" aria-label="Selected join keys">
            <p><strong>Main file (left):</strong> {file?.name || 'Protected input'} · key: {leftKey || 'not selected'}</p>
            <p><strong>Second file (right):</strong> {joinFile?.name || (joinPath ? 'Protected input' : 'not selected')} · key: {rightKey || 'not selected'}</p>
            {additionalJoins.map((stage, index) => <p key={index}><strong>Join {index + 2}:</strong> previous result key {stage.leftKey || 'not selected'} → input {index + 3} ({stage.file?.name || (stage.path ? 'protected input' : 'not selected')}) key {stage.rightKey || 'not selected'}.</p>)}
          </div>
          <details>
            <summary>Join formats, limits and input cleaning</summary>
            <p>Inputs can be CSV, TSV, JSON, Parquet or a supported XLSX sheet; the output is CSV and does not retain workbook formatting or formulas. JSON must be an array of flat records with the same fields; Parquet must use supported flat types. XLSX join sheets cannot contain formula cells. Numbers, dates and booleans are converted to text. Empty left keys never match. Added columns use right., right2., and subsequent prefixes. Each joined CSV is limited to 20 MiB and 200 columns; total processing is also limited.</p>
            <p>Optionally choose an approved, single-input workflow to clean each added input before joining. Its steps are copied into the new version; they do not update automatically. Input workflows with quality rules, pivots, additional worksheets or joins are not supported. Save and approve the new version before running it.</p>
          </details>
          {workflow.join_template && <button disabled={busy} onClick={() => {
            if (editJoins) applyJoinTemplate(workflow)
            else setEditJoins(true)
            setReview(null)
          }}>{editJoins ? 'Cancel editing joins' : 'Edit joins for a new draft version'}</button>}
          {editJoins && <p>Changes will not affect the current version. Save a new draft and approve it before reviewing a run.</p>}
          <label>Second data file <input type="file" accept=".csv,.tsv,.xlsx,.json,.parquet" disabled={busy} onChange={event => {
            setJoinFile(event.target.files?.[0] || null)
            setJoinPath('')
            setJoinColumns([])
            setJoinSheets([])
            setJoinSheet('')
            setRightKey(workflow.join_template?.right_key || '')
            setReview(null)
          }} /></label>
          <button disabled={busy || !joinFile} onClick={uploadJoinFile}>Upload second file</button>
          {!busy && !joinFile && <p className="workflow-guidance">Choose the second data file before uploading it.</p>}
          {joinSheets.length > 0 && <label>Second file worksheet <select value={joinSheet} disabled={busy} onChange={async event => {
            const sheet = event.target.value
            setJoinSheet(sheet)
            setJoinColumns([])
            setReview(null)
            if (!sheet) return
            setBusy(true)
            setError('')
            try {
              const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/columns`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ source_path: joinPath, sheet_name: sheet }),
              })
              setJoinColumns(result.columns)
            } catch (err) { setError(err.message) } finally { setBusy(false) }
          }}><option value="">Select a worksheet</option>{joinSheets.map(sheet => <option key={sheet} value={sheet}>{sheet}</option>)}</select></label>}
          <label>Cleaned output join column <input value={leftKey} disabled={busy || joinsLocked} onChange={event => {
            setLeftKey(event.target.value)
            setReview(null)
          }} /></label>
          <p>Use the column name after the cleaning steps, including any rename.</p>
          <label>Second input cleaning <select value={joinInputWorkflow} disabled={busy || joinsLocked} onChange={event => {
            setJoinInputWorkflow(event.target.value); setRightKey(''); setReview(null)
          }}>
            <option value="">No additional cleaning</option>
            {joinInputWorkflow && !inputWorkflows.some(item => item.id === joinInputWorkflow) && <option value={joinInputWorkflow}>Saved input workflow (no longer eligible)</option>}
            {inputWorkflows.map(item => <option key={item.id} value={item.id}>{item.name} · version {item.version}</option>)}
          </select></label>
          {joinInputWorkflow ? <label>Second file join column after cleaning <input value={rightKey} disabled={busy || joinsLocked} onChange={event => {
            setRightKey(event.target.value); setReview(null)
          }} /></label> :
          <label>Second file join column <select value={rightKey} disabled={busy || joinsLocked} onChange={event => {
            setRightKey(event.target.value)
            setReview(null)
          }}>
            <option value="">Select a column</option>
            {joinColumns.map(column => <option key={column} value={column}>{column}</option>)}
          </select></label>}
          <label>Join type <select value={joinType} disabled={busy || joinsLocked} onChange={event => {
            setJoinType(event.target.value)
            setReview(null)
          }}>
            <option value="left">Keep all cleaned rows (left)</option>
            <option value="inner">Keep matched rows only (inner)</option>
          </select></label>
          {additionalJoins.map((stage, index) => <div key={index}>
            <h4>Join {index + 2}: input {index + 3}</h4>
            <label>Data file <input type="file" accept=".csv,.tsv,.xlsx,.json,.parquet" disabled={busy} onChange={event => updateAdditionalJoin(index, {
              file: event.target.files?.[0] || null, path: '', columns: [], sheets: [], sheetName: '',
              rightKey: workflow.additional_join_templates?.[index]?.right_key || '',
            })} /></label>
            <button disabled={busy || !stage.file} onClick={() => uploadAdditionalJoin(index)}>Upload input {index + 3}</button>
            {!busy && !stage.file && <p className="workflow-guidance">Choose a file for input {index + 3} before uploading it.</p>}
            {stage.sheets?.length > 0 && <label>Worksheet <select value={stage.sheetName} disabled={busy} onChange={async event => {
              const sheet = event.target.value
              updateAdditionalJoin(index, { sheetName: sheet, columns: [] })
              if (!sheet) return
              setBusy(true)
              setError('')
              try {
                const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(selected)}/columns`, {
                  method: 'POST', headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ source_path: stage.path, sheet_name: sheet }),
                })
                updateAdditionalJoin(index, { columns: result.columns })
              } catch (err) { setError(err.message) } finally { setBusy(false) }
            }}><option value="">Select a worksheet</option>{stage.sheets.map(sheet => <option key={sheet} value={sheet}>{sheet}</option>)}</select></label>}
            <label>Previous result join column <input value={stage.leftKey} disabled={busy || joinsLocked} onChange={event => updateAdditionalJoin(index, { leftKey: event.target.value })} /></label>
            <label>Input cleaning <select value={stage.inputWorkflow || ''} disabled={busy || joinsLocked} onChange={event => updateAdditionalJoin(index, { inputWorkflow: event.target.value, rightKey: '' })}>
              <option value="">No additional cleaning</option>
              {stage.inputWorkflow && !inputWorkflows.some(item => item.id === stage.inputWorkflow) && <option value={stage.inputWorkflow}>Saved input workflow (no longer eligible)</option>}
              {inputWorkflows.map(item => <option key={item.id} value={item.id}>{item.name} · version {item.version}</option>)}
            </select></label>
            {stage.inputWorkflow ? <label>New file join column after cleaning <input value={stage.rightKey} disabled={busy || joinsLocked} onChange={event => updateAdditionalJoin(index, { rightKey: event.target.value })} /></label> :
            <label>New file join column <select value={stage.rightKey} disabled={busy || joinsLocked} onChange={event => updateAdditionalJoin(index, { rightKey: event.target.value })}>
              <option value="">Select a column</option>
              {stage.columns.map(column => <option key={column} value={column}>{column}</option>)}
            </select></label>}
            <label>Join type <select value={stage.joinType} disabled={busy || joinsLocked} onChange={event => updateAdditionalJoin(index, { joinType: event.target.value })}>
              <option value="left">Keep all previous rows (left)</option>
              <option value="inner">Keep matched rows only (inner)</option>
            </select></label>
            {!joinsLocked && <button disabled={busy || index !== additionalJoins.length - 1} onClick={() => {
              setAdditionalJoins(current => current.filter((_, position) => position !== index))
              setReview(null)
            }}>Remove last join</button>}
          </div>)}
          {!joinsLocked && <button disabled={busy} onClick={() => {
            setAdditionalJoins(current => [...current, { file: null, path: '', columns: [], sheets: [], sheetName: '', leftKey: '', rightKey: '', joinType: 'left' }])
            setReview(null)
          }}>Add another join</button>}
          {!joinsLocked && <button disabled={busy || !joinsReady} onClick={saveJoinVersion}>Save joins as a new draft version</button>}
          {!joinsLocked && !busy && !joinsReady && <p className="workflow-guidance">Upload every join input and choose its keys before saving the joins.</p>}
          {pendingInputWorkflows && <p>Save and approve the join version to use the chosen input cleaning steps.</p>}
        </div>}
        {workflow.expected_columns.some(column => !mapping[column]) && <p className="workflow-guidance">Choose a matching input column for every required workflow column before validation.</p>}
        {editJoins && <p className="workflow-guidance">Save or cancel join edits before validating this run.</p>}
        {joinEnabled && !joinsReady && <p className="workflow-guidance">Upload each join input and select its worksheet and join columns as needed before validation.</p>}
        <button className="primary" disabled={busy || editJoins || workflow.expected_columns.some(column => !mapping[column]) || (joinEnabled && (!joinsReady || pendingInputWorkflows))} aria-describedby={validationHelp ? 'workflow-validation-help' : undefined} onClick={prepare}>Validate and review</button>
        {validationHelp && <p className="workflow-guidance" id="workflow-validation-help">{validationHelp}</p>}
      </div>}
      {error && <div className="workflow-alert" role="alert"><strong>Action could not be completed</strong><p>{error}</p><p>Check the message and your selections, then try again.</p></div>}
    </section>
    <section className="card workflow-review" id="workflow-review" aria-labelledby="workflow-review-heading">
      <h2 id="workflow-review-heading" ref={reviewHeadingRef} tabIndex={-1}>3. Review before running</h2>
      {!review ? <p>After uploading and matching your data, select <strong>Validate and review</strong> above. The review and confirmation button will appear here.</p> : <>
      <div className="workflow-review-summary">
        <h3>Review summary</h3>
        <p><strong>Input:</strong> {file?.name || 'Protected input'} ({review.input_format?.toUpperCase()}{review.sheet_name ? `, worksheet ${review.sheet_name}` : ''}) · {review.input_rows} rows.</p>
        <p><strong>Mappings:</strong> {Object.entries(mapping).map(([name, value]) => `${name} ← ${value}`).join(', ') || 'None selected'}.</p>
        <p><strong>Joins:</strong> {review.join
          ? [review.join, ...(review.additional_joins || [])].map((stage, index) => `Join ${index + 1}: ${stage.left_key} to ${stage.right_key} (${stage.join_type})`).join('; ')
          : 'None'}.</p>
        <p><strong>Quality:</strong> {review.quality_findings?.length ? `${review.quality_findings.length} finding(s)${review.quality_blocked ? ', including blocking findings' : ''}` : 'No findings reported'}.</p>
        <p><strong>Output:</strong> {review.output_manifest?.length
          ? `Named CSV outputs: ${review.output_manifest.map(output => output.name).join(', ')}`
          : review.input_format === 'xlsx' && !review.join ? 'XLSX workbook' : 'CSV'}.</p>
      </div>
      <p>Checked the {review.input_format === 'xlsx' ? 'workbook' : 'CSV'} structure and matched columns across all {review.input_rows} input rows. Values are treated as text; their accuracy is not automatically checked. {review.output_manifest?.length ? 'Named output counts appear below.' : `The output will have ${review.output_rows} rows.`} The tables show the first five rows only and may not correspond after duplicate removal.</p>
      <p>This review expires after ten minutes. If the file changes, review it again before running.</p>
      {review.output_manifest?.length > 0 && review.input_format === 'xlsx' && <p role="alert">Named outputs are CSV. Workbook sheets, formatting and formulas are not preserved; branch input sheets cannot contain formula cells.</p>}
      {review.formula_count > 0 && !review.join && !review.output_manifest?.length && <p role="alert">The output contains {review.formula_count} formulas; {review.calculated_formula_count} were calculated locally. Only bounded integer arithmetic and SUM are supported; other formulas have no cached result. Verify all results and recalculate in a compatible spreadsheet application. Formulas may have side effects or contact external services when opened. Open only workbooks you trust.</p>}
      {!review.join && !review.output_manifest?.length && review.uncalculated_formulas?.length > 0 && <p>Uncalculated cells (first 20): {review.uncalculated_formulas.map(item => `${item.sheet}!${item.cell}`).join(', ')}.</p>}
      {review.join && review.input_format === 'xlsx' && <p role="alert">The joined result is CSV; workbook sheets, formatting and formulas are not preserved. The selected sheet cannot contain formula cells.</p>}
      {review.extra_columns.length > 0 && <p>Additional columns in this file: {review.extra_columns.join(', ')}. These will be included in the output.</p>}
      {review.quality_findings?.length > 0 && <div role="alert">
        <strong>Data-quality results</strong>
        <QualityFindings findings={review.quality_findings} />
        {review.quality_blocked && <div>
          <p>These rules are set to stop the run. Fix the input and review again, or choose to continue anyway; your choice is recorded in run history.</p>
          <label><input type="checkbox" checked={acceptFailures} disabled={busy} onChange={event => setAcceptFailures(event.target.checked)} /> I reviewed these failures and want to run anyway.</label>
        </div>}
      </div>}
      <RunComparison comparison={review.comparison} />
      <OutputComparison comparison={review.output_comparison} />
      {review.comparison?.notes?.length > 0 && <p>Comparison notes are informational only and never prevent a run.</p>}
      {review.join && <div>
        <p>Changes to any input require another review.</p>
        {[review.join, ...(review.additional_joins || [])].map((stage, index) => <p key={index}>
          Join {index + 1}: {stage.left_key} to input {index + 2} {stage.right_key} ({stage.join_type}){stage.sheet_name ? `, worksheet ${stage.sheet_name}` : ''}.
        </p>)}
      </div>}
      <p>Ordinary downloads are not encrypted. Spreadsheet software may interpret CSV values beginning with =, +, - or @ as formulas; review the data before opening it.</p>
      <PreviewTable title="Before" columns={review.input_columns} rows={review.before} />
      {review.output_manifest?.length
        ? review.output_manifest.map(output => <div key={output.name}>
          <p>Output {output.name}: {output.rows} rows, from {output.node}.</p>
          <PreviewTable title={`Preview: ${output.name}`} columns={output.columns} rows={output.sample} />
        </div>)
        : <PreviewTable title="After" columns={review.output_columns} rows={review.after} />}
      {(review.sheet_previews || []).map(sheet => <div key={sheet.sheet_name}>
        <h4>Additional worksheet: {sheet.sheet_name}</h4>
        <PreviewTable title="Before" columns={sheet.input_columns} rows={sheet.before} />
        <PreviewTable title="After" columns={sheet.output_columns} rows={sheet.after} />
      </div>)}
      {(review.join_input_previews || []).map(input => <div key={input.input_index}>
        <h4>Input {input.input_index} cleaning</h4>
        <PreviewTable title="Before" columns={input.input_columns} rows={input.before} />
        <PreviewTable title="After" columns={input.output_columns} rows={input.after} />
      </div>)}
      <h4>Step results</h4>
      <ol>{review.steps.map((step, index) => <li key={index}>
        {step.branch ? `Branch ${step.branch}: ` : step.sheet_name ? `${step.sheet_name}: ` : step.input_index ? `Input ${step.input_index}: ` : ''}{step.action === 'join' ? `Join: ${step.matched_rows} matched, ${step.unmatched_rows} unmatched; ${step.rows_after} output rows` : `${step.action.replaceAll('_', ' ')}: ${step.rows_before} → ${step.rows_after} rows; ${step.changed} values or rows changed`}
      </li>)}</ol>
      <div className="button-row">
        <button className="primary" disabled={busy || (review.quality_blocked && !acceptFailures)} aria-describedby={busy || (review.quality_blocked && !acceptFailures) ? 'workflow-run-help' : undefined} onClick={run}>Confirm and run</button>
        <button disabled={busy} onClick={() => setReview(null)}>Cancel</button>
      </div>
      {(busy || (review.quality_blocked && !acceptFailures)) && <p className="workflow-guidance" id="workflow-run-help">{busy ? 'An action is in progress.' : 'Review the blocking findings above and explicitly choose to continue, or correct the input and review again.'}</p>}
      </>}
    </section>
    <section className="card workflow-history" id="workflow-history">
      <h2>4. Workflow run history and export</h2>
      <button disabled={busy} onClick={() => refresh().catch(err => setError(err.message))}>Refresh history</button>
      <p>Downloads are not encrypted unless you select encrypted ZIP. Spreadsheet software may interpret CSV values as formulas.</p>
      {error && <p role="alert">{error}</p>}
      <p>Local folder delivery is optional and saves an unencrypted file named for the run, without overwriting existing files. A folder may be synced by other software. Use the encrypted ZIP option instead when appropriate.</p>
      {deliveryStatus && <p role="status">{deliveryStatus}</p>}
      <details>
        <summary>Review interrupted workflow files</summary>
        <p>Inspect recorded delivery temporary files and incomplete encrypted run bundles. Delivery files may contain plaintext. Files are removed only after your confirmation; older unrecorded delivery files are not listed.</p>
        <button disabled={busy} onClick={inspectCleanup}>Inspect recorded temporary files</button>
        {cleanupCandidates && !cleanupCandidates.length && <p>No recorded temporary files.</p>}
        {cleanupCandidates?.map(item => <div key={item.id}>
          <p>{item.kind === 'bundle' ? 'Incomplete encrypted bundle' : 'Delivery temporary file'}: {item.folder}\{item.name} — {item.state}{item.error && `: ${item.error}`}</p>
          {item.state !== 'unavailable' && <button disabled={busy} onClick={() => removeCleanup(item)}>
            {item.state === 'missing' ? 'Forget missing file record' : 'Remove this temporary file'}
          </button>}
        </div>)}
      </details>
      <details>
        <summary>Compare output values</summary>
        <p>Choose two completed runs in the same workflow family, a unique nonempty key, and columns to compare. Outputs are read locally. Counts appear first; displaying values is optional and may expose sensitive data on screen. Formula cells in selected columns are not supported.</p>
        <label>Earlier run <select value={comparePrevious} disabled={busy} onChange={event => {
          setComparePrevious(event.target.value); setCompareOutput(''); setCompareKey(''); setCompareColumns([]); setValueComparison(null)
        }}>
          <option value="">Select a run</option>
          {history.filter(item => item.status === 'completed' && (item.output_path || item.output_manifest?.length)).map(item =>
            <option key={item.id} value={item.id}>{item.workflow_name} · v{item.workflow_version} · {item.started_at}</option>)}
        </select></label>
        <label>Later run <select value={compareCurrent} disabled={busy} onChange={event => {
          setCompareCurrent(event.target.value); setCompareOutput(''); setCompareKey(''); setCompareColumns([]); setValueComparison(null)
        }}>
          <option value="">Select a run</option>
          {history.filter(item => item.status === 'completed' && (item.output_path || item.output_manifest?.length)).map(item =>
            <option key={item.id} value={item.id}>{item.workflow_name} · v{item.workflow_version} · {item.started_at}</option>)}
        </select></label>
        {(previousRun?.output_manifest?.length > 0 || currentRun?.output_manifest?.length > 0) && <label>Named output <select value={compareOutput} disabled={busy} onChange={event => {
          setCompareOutput(event.target.value); setCompareKey(''); setCompareColumns([]); setValueComparison(null)
        }}>
          <option value="">Select an output in both runs</option>
          {namedOutputs.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
        </select></label>}
        <label>Unique key <select value={compareKey} disabled={busy} onChange={event => {
          setCompareKey(event.target.value); setCompareColumns(current => current.filter(column => column !== event.target.value)); setValueComparison(null)
        }}>
          <option value="">Select a key</option>
          {comparableColumns.map(column => <option key={column} value={column}>{column}</option>)}
        </select></label>
        <fieldset><legend>Columns to compare</legend>
          {comparableColumns.filter(column => column !== compareKey).map(column => <label key={column}>
            <input type="checkbox" checked={compareColumns.includes(column)} disabled={busy} onChange={event => {
              setCompareColumns(current => event.target.checked ? [...current, column] : current.filter(item => item !== column)); setValueComparison(null)
            }} /> {column}
          </label>)}
        </fieldset>
        <button disabled={busy || !comparePrevious || !compareCurrent || !compareKey || !compareColumns.length} onClick={() => compareValues(false)}>Compare counts</button>
        {valueComparison && <div>
          <p>Added: {valueComparison.added_rows}; removed: {valueComparison.removed_rows}; changed: {valueComparison.changed_rows}; unchanged: {valueComparison.unchanged_rows}.</p>
          {!valueComparison.samples && valueComparison.changed_rows > 0 && <button disabled={busy} onClick={() => compareValues(true)}>Show changed values</button>}
          {valueComparison.samples && <div>
            <button disabled={busy} onClick={() => setValueComparison(current => ({ ...current, samples: undefined }))}>Hide values</button>
            {valueComparison.samples_truncated && <p>Showing the first 20 changed keys.</p>}
            <ul>{valueComparison.samples.map((sample, index) => <li key={index}>
              Key: {sample.key}{sample.key_truncated && ' (truncated)'}
              <ul>{sample.changes.map(change => <li key={change.column}>{change.column}: {change.before} → {change.after}{change.truncated && ' (truncated)'}</li>)}</ul>
            </li>)}</ul>
          </div>}
        </div>}
      </details>
      <div className="workflow-export">
        <h3>Download options</h3>
        <p>{webMode ? 'Workflow outputs are stored encrypted at rest on the account service. Downloads are decrypted only for your authenticated request.' : 'These options apply to downloads below. Saving a local copy remains unencrypted.'}</p>
        <EncryptedExportOptions enabled={encrypted} setEnabled={setEncrypted} password={password} setPassword={setPassword} confirmation={confirmation} setConfirmation={setConfirmation} webMode={webMode} />
      </div>
      {!history.length && <p>No workflow runs yet.</p>}
      {history.map(run => <div className="history-item" id={`workflow-history-run-${run.id}`} key={run.id}>
        <div>
          <strong>{run.workflow_name}</strong> · {run.status === 'running' ? 'Started; completion not confirmed' : run.status}
          <div>Version {run.workflow_version} · Input: {run.input_name}</div>
          {run.automatic_schedule_id && <div>Automatic schedule: {run.automatic_schedule_id}</div>}
          {run.connection && <div>
            Connected from schedule {run.connection.upstream_schedule_id}, run {run.connection.upstream_run_id}
            {run.connection.output_name ? `, output ${run.connection.output_name}` : ', single output'}.
            {' '}Upstream digest: {run.connection.output_sha256}.
          </div>}
          {run.connection_gate && <div>Downstream success gate: {run.connection_gate.status}
            {run.connection_gate.checks?.length ? ` · passed checks: ${run.connection_gate.checks.join(', ')}` : ''}
          </div>}
          {run.automatic_input_names && <div>Scheduled input files: {run.automatic_input_names.join(', ')}</div>}
          {run.change_report && <div>Change report for {run.change_report.input}: {run.change_report.counts.added_rows} added, {run.change_report.counts.changed_rows} changed, {run.change_report.counts.removed_rows} removed, {run.change_report.counts.unchanged_rows} unchanged.</div>}
          <div>Started: {new Date(run.started_at).toLocaleString()}</div>
          {run.finished_at && <div>Finished: {new Date(run.finished_at).toLocaleString()}</div>}
          {run.status === 'completed' && <div>{run.input_rows} input rows{run.output_manifest?.length ? ' (named outputs below)' : ` → ${run.output_rows} output rows`}</div>}
          {run.error && <div>{run.error}</div>}
          <WorkflowEvidence run={run} />
          <details>
            <summary>Run details</summary>
            <p>Engine: {run.engine_version}</p>
            {run.quality_override && <p>You chose to run despite {run.quality_override.failed_rules} failing stop rule(s) on {new Date(run.quality_override.accepted_at).toLocaleString()}.</p>}
            {run.quality_findings?.length > 0 && <div><strong>Data-quality results</strong><QualityFindings findings={run.quality_findings} /></div>}
            <RunComparison comparison={run.comparison} />
            <OutputComparison comparison={run.output_comparison} />
            {run.formula_count > 0 && !run.join && <p>{run.formula_count} formulas preserved; {run.calculated_formula_count == null ? 'local calculation was not available for this run' : `${run.calculated_formula_count} calculated locally`}. Verify and recalculate in a compatible spreadsheet application.</p>}
            {run.validation && <div>
              <p>Reviewed: {new Date(run.validation.reviewed_at).toLocaleString()}. Input structure and column matching checked across all rows.</p>
              {run.validation.extra_columns.length > 0 && <p>Additional columns: {run.validation.extra_columns.join(', ')}</p>}
            </div>}
            {Object.keys(run.column_mapping || {}).length > 0 && <div>
              <strong>Column matching</strong>
              <ul>{Object.entries(run.column_mapping).map(([expected, actual]) => <li key={expected}>{expected}: {actual}</li>)}</ul>
            </div>}
            {run.steps && <div>
              <strong>Completed steps</strong>
              <ol>{run.steps.map((step, index) => <li key={index}>
                {step.branch ? `Branch ${step.branch}: ` : step.sheet_name ? `${step.sheet_name}: ` : step.input_index ? `Input ${step.input_index}: ` : ''}{step.action === 'join' ? `Join: ${step.matched_rows} matched, ${step.unmatched_rows} unmatched; ${step.rows_after} output rows` : `${step.action.replaceAll('_', ' ')}: ${step.rows_before} → ${step.rows_after} rows; ${step.changed} values or rows changed`}
              </li>)}</ol>
            </div>}
            {run.join && <p>Second input: {run.join.source_path}{run.join.sheet_name ? `, worksheet ${run.join.sheet_name}` : ''}. Keys: {run.join.left_key} and {run.join.right_key}; {run.join.join_type} join.</p>}
            {(run.additional_joins || []).map((stage, index) => <p key={index}>Input {index + 3}: {stage.source_path}{stage.sheet_name ? `, worksheet ${stage.sheet_name}` : ''}. Keys: {stage.left_key} and {stage.right_key}; {stage.join_type} join.</p>)}
          </details>
        </div>
        <div className="workflow-output-actions">
        {['completed', 'failed', 'blocked'].includes(run.status) && <button disabled={busy} onClick={() => deleteRun(run)}>Delete run and vault output</button>}
        {!webMode && run.status === 'completed' && run.output_path && <button disabled={busy} onClick={() => saveLocalOutput(run)}>Save unencrypted copy to a local folder</button>}
        {run.status === 'completed' && run.output_path && (encrypted ? <button onClick={() => encryptedOutput(run.output_path)}>Download encrypted ZIP</button> : <>
          <DownloadLink request={request} url={`${BACKEND}/download?path=${encodeURIComponent(run.output_path)}`}
            label={run.output_path.toLowerCase().endsWith('.xlsx') ? 'Download XLSX' : 'Download CSV'}
            onError={err => setError(err.message)} />
          {webMode && <button onClick={() => saveOutputAs(`${BACKEND}/download?path=${encodeURIComponent(run.output_path)}`, run.output_path.split(/[\\/]/).pop() || 'falconbroom-output.csv')}>Save as…</button>}
          {webMode && <button disabled={busy} onClick={() => saveOutputToFolder(
            `${BACKEND}/download?path=${encodeURIComponent(run.output_path)}`,
            `${run.id}-${(run.output_path.split(/[\\/]/).pop() || 'falconbroom-output.csv').replace(/[\\/]/g, '_')}`,
          )}>Save to folder…</button>}
        </>)}
        {run.status === 'completed' && run.output_manifest?.map(output => <div key={output.name}>
          <span>{output.name}: {output.rows} rows; columns: {output.columns.join(', ')}</span>
          {encrypted
            ? <button onClick={() => encryptedOutput(null, { run_id: run.id, output_name: output.name })}>Download {output.name} encrypted ZIP</button>
            : <>
              <DownloadLink request={request} url={`${BACKEND}/desktop/reusable-workflows/history/${encodeURIComponent(run.id)}/outputs/${encodeURIComponent(output.name)}`}
                label={`Download ${output.name} CSV`} onError={err => setError(err.message)} />
              {webMode && <button onClick={() => saveOutputAs(`${BACKEND}/desktop/reusable-workflows/history/${encodeURIComponent(run.id)}/outputs/${encodeURIComponent(output.name)}`, `${output.name}.csv`)}>Save as…</button>}
              {webMode && <button disabled={busy} onClick={() => saveOutputToFolder(
                `${BACKEND}/desktop/reusable-workflows/history/${encodeURIComponent(run.id)}/outputs/${encodeURIComponent(output.name)}`,
                `${run.id}-${output.name}.csv`,
              )}>Save to folder…</button>}
            </>}
        </div>)}
        </div>
      </div>)}
    </section>
    <section className="card" id="workflow-reminders">
      <h2>Workflow reminders</h2>
      <p>Reminders appear only while you are signed in and the app is open. They do not scan folders or run workflows; review and confirmation are still required. Missed reminders remain due until acknowledged. Intervals use fixed 24-hour days, so the local time may change with daylight saving time.</p>
      <p>Select an approved workflow above, then choose a folder to remember or first upload a file to use a protected vault input.</p>
      <label>Input
        <select value={scheduleKind} disabled={busy} onChange={event => setScheduleKind(event.target.value)}>
          <option value="folder">Choose a local folder</option>
          <option value="vault">Use the uploaded vault file above</option>
        </select>
      </label>
      {scheduleKind === 'folder' ? <div>
        <button disabled={busy} onClick={async () => {
          try {
            const chosen = await window.__TAURI_INTERNALS__.invoke('choose_workflow_folder')
            if (chosen) setFolder(chosen)
          } catch (err) { setError(String(err)) }
        }}>Choose folder</button>
        {folder && <span> {folder}</span>}
      </div> : <p>{uploadedPath ? `Selected protected input: ${uploadedPath}` : 'Upload and match a file above first.'}</p>}
      <label>First reminder
        <input type="datetime-local" value={firstDue} disabled={busy} onChange={event => setFirstDue(event.target.value)} />
      </label>
      <label>Repeat
        <select value={intervalDays} disabled={busy} onChange={event => setIntervalDays(event.target.value)}>
          <option value="1">Every day</option>
          <option value="7">Every 7 days</option>
          <option value="30">Every 30 days</option>
        </select>
      </label>
      <button disabled={busy || workflow?.status !== 'approved' || !firstDue || !(scheduleKind === 'folder' ? folder : uploadedPath)} onClick={createReminder}>Save reminder</button>
      {!schedules.length && <p>No reminders yet.</p>}
      {schedules.map(schedule => <div className="history-item" key={schedule.id}>
        <div>
          <strong>{schedule.workflow_name}</strong> · version {schedule.workflow_version}
          <div>{schedule.input_kind === 'folder' ? 'Folder' : 'Vault input'}: {schedule.input_path}</div>
          <div>Next reminder: {new Date(schedule.next_due).toLocaleString()} · every {schedule.interval_days} days</div>
          {new Date(schedule.next_due).getTime() <= Date.now() && <strong>Due for review</strong>}
        </div>
        <div className="history-actions">
          <button disabled={busy} onClick={() => openReminder(schedule)}>Open for review</button>
          <button disabled={busy || new Date(schedule.next_due).getTime() > Date.now()} onClick={() => changeReminder(schedule, 'acknowledge')}>Acknowledge reminder</button>
          <button disabled={busy} onClick={() => changeReminder(schedule, 'remove')}>Remove reminder</button>
        </div>
      </div>)}
      <p>Acknowledging skips missed occurrences and sets the next future reminder. It does not mark a run as completed.</p>
    </section>
    <AutomaticWorkflowSchedules key={selected || 'none'} workflow={workflow}
      currentInputs={[{ path: uploadedPath, sheet: sheetName }, { path: joinPath, sheet: joinSheet },
        ...additionalJoins.map(stage => ({ path: stage.path, sheet: stage.sheetName }))]}
      mapping={mapping} request={request} jsonRequest={jsonRequest}
      revision={scheduleRevision} onSchedulesChanged={onSchedulesChanged} onRetentionChanged={refresh} history={history}
      setSchedulePassphrase={setSchedulePassphrase} schedulePassphrases={schedulePassphrases} webMode={webMode}
      browserMode={browserMode} helperAccountId={helperAccountId}
      browserNotificationError={browserNotificationError}
      onBrowserNotificationsChange={onBrowserNotificationsChange} />
  </div>
}
