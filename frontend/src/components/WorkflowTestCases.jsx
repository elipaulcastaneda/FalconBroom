import React, { useEffect, useState } from 'react'
import { BACKEND } from '../config'
import FinancialMatchCounts from './FinancialMatchCounts'

const MAX_FILE = 512 * 1024
const MAX_TOTAL = 2 * 1024 * 1024

function fixtureFormat(file) {
  const format = file?.name.split('.').pop()?.toLowerCase()
  if (!file || !['csv', 'tsv', 'json', 'parquet', 'xlsx'].includes(format)) {
    throw new Error('Choose a CSV, TSV, JSON, Parquet or XLSX example file.')
  }
  if (!file.size || file.size > MAX_FILE) throw new Error('Each example must be nonempty and no larger than 512 KiB.')
  return format
}

function encodeFixture(file, sheet) {
  const format = fixtureFormat(file)
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const data = typeof reader.result === 'string' ? reader.result : ''
      const marker = ';base64,'
      const position = data.indexOf(marker)
      if (position < 0) { reject(new Error('Could not encode the example file.')); return }
      resolve({ format, content: data.slice(position + marker.length), sheet_name: format === 'xlsx' ? (sheet.trim() || null) : null })
    }
    reader.onerror = () => reject(new Error('Could not read the example file.'))
    reader.onabort = () => reject(new Error('Reading the example file was canceled.'))
    reader.readAsDataURL(file)
  })
}

export default function WorkflowTestCases({ workflow, request, jsonRequest }) {
  const [cases, setCases] = useState([])
  const [name, setName] = useState('')
  const [input, setInput] = useState(null)
  const [inputSheet, setInputSheet] = useState('')
  const [expected, setExpected] = useState(null)
  const [expectedOutputs, setExpectedOutputs] = useState({})
  const [joinFiles, setJoinFiles] = useState([])
  const [joinSheets, setJoinSheets] = useState([])
  const [mapping, setMapping] = useState('')
  const [expectedBlocked, setExpectedBlocked] = useState(false)
  const [synthetic, setSynthetic] = useState(false)
  const [results, setResults] = useState({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const endpoint = `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(workflow.id)}/test-cases`
  const joins = workflow.join_template ? [workflow.join_template, ...(workflow.additional_join_templates || [])] : []
  const outputNames = workflow.branch_graph?.outputs.map(output => output.name) || []

  useEffect(() => {
    let active = true
    jsonRequest(request, endpoint).then(result => {
      if (active) setCases(result.test_cases)
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [request, endpoint, jsonRequest])

  async function refresh() {
    const result = await jsonRequest(request, endpoint)
    setCases(result.test_cases)
  }

  async function saveCase() {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      if (!synthetic) throw new Error('Confirm that every example contains synthetic data.')
      if (!name.trim()) throw new Error('Enter a name for this test case.')
      if (joins.length > 48) throw new Error('Test cases support at most 48 join inputs.')
      const files = [input, ...joins.map((_, index) => joinFiles[index]), ...(outputNames.length ? outputNames.map(name => expectedOutputs[name]) : [expected])]
      files.forEach(fixtureFormat)
      if (files.reduce((sum, file) => sum + file.size, 0) > MAX_TOTAL) throw new Error('The example files together cannot exceed 2 MiB.')
      const isWorkbook = fixtureFormat(input) === 'xlsx' && joins.length === 0
      if (outputNames.length && outputNames.some(name => fixtureFormat(expectedOutputs[name]) !== 'csv')) {
        throw new Error('Choose a CSV expected file for every named output.')
      }
      if (!outputNames.length && fixtureFormat(expected) !== (isWorkbook ? 'xlsx' : 'csv')) {
        throw new Error(`Choose an expected ${isWorkbook ? 'XLSX' : 'CSV'} output file.`)
      }
      let columnMapping = {}
      if (mapping.trim()) {
        try { columnMapping = JSON.parse(mapping) } catch { throw new Error('Column mapping must be a JSON object.') }
        if (!columnMapping || Array.isArray(columnMapping) || typeof columnMapping !== 'object' ||
            Object.values(columnMapping).some(value => typeof value !== 'string')) {
          throw new Error('Column mapping must contain column names as text.')
        }
      }
      const inputFile = await encodeFixture(input, inputSheet)
      const expectedFile = outputNames.length ? null : await encodeFixture(expected, isWorkbook ? inputSheet : '')
      const outputs = Object.fromEntries(await Promise.all(outputNames.map(async name => [name, await encodeFixture(expectedOutputs[name], '')])))
      const joinInputs = await Promise.all(joins.map((_, index) => encodeFixture(joinFiles[index], joinSheets[index] || '')))
      await jsonRequest(request, endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name.trim(), input_file: inputFile, join_inputs: joinInputs,
          expected_file: expectedFile, expected_outputs: outputs, column_mapping: columnMapping, expected_blocked: expectedBlocked, confirm_synthetic: true }),
      })
      await refresh()
      setSynthetic(false)
      setMessage('Test case saved in the protected workflow library.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function runCase(item) {
    setBusy(true)
    setError('')
    setMessage('')
    setResults(current => {
      const next = { ...current }
      delete next[item.id]
      return next
    })
    try {
      const result = await jsonRequest(request, `${endpoint}/${encodeURIComponent(item.id)}/run`, { method: 'POST' })
      setResults(current => ({ ...current, [item.id]: result }))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function deleteCase(item) {
    if (!window.confirm(`Delete the test case "${item.name}" from this workflow family?`)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(item.id)}`, { method: 'DELETE' })
      await refresh()
      setMessage('Test case deleted.')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return <details>
    <summary>Synthetic workflow test cases</summary>
    <p>Create examples with synthetic data only. Cases are encrypted locally and available to versions in this workflow family. Run them on a draft or approved version whenever you choose; tests do not approve a version, create output files, or add workflow run history.</p>
    <p>Each file is limited to 512 KiB, with 2 MiB and 20,000 cells across selected tables, including edited workbook sheets. Expected output must be CSV, or XLSX for a workbook without joins. XLSX tests compare sheet names and the values, types and formula expressions on the main and edited sheets, not formatting, other sheets' contents or calculated formula caches. Row and column order must match.</p>
    {workflow.status === 'archived' ? <p>Restore this workflow version before adding or running tests.</p> : <div>
      <label>Test case name <input maxLength="100" value={name} disabled={busy} onChange={event => setName(event.target.value)} /></label>
      <label>Synthetic main input <input type="file" accept=".csv,.tsv,.json,.parquet,.xlsx" disabled={busy} onChange={event => {
        setInput(event.target.files?.[0] || null); setInputSheet(''); setSynthetic(false)
      }} /></label>
      {input?.name.toLowerCase().endsWith('.xlsx') && <label>Main worksheet name (required for multiple sheets) <input value={inputSheet} disabled={busy} onChange={event => setInputSheet(event.target.value)} /></label>}
      {joins.map((stage, index) => <div key={index}>
        <label>Synthetic input {index + 2} ({stage.left_key} to {stage.right_key}) <input type="file" accept=".csv,.tsv,.json,.parquet,.xlsx" disabled={busy} onChange={event => {
          const file = event.target.files?.[0] || null
          setJoinFiles(current => { const next = [...current]; next[index] = file; return next })
          setJoinSheets(current => { const next = [...current]; next[index] = ''; return next })
          setSynthetic(false)
        }} /></label>
        {joinFiles[index]?.name.toLowerCase().endsWith('.xlsx') && <label>Input {index + 2} worksheet name (required for multiple sheets) <input value={joinSheets[index] || ''} disabled={busy} onChange={event => {
          const value = event.target.value
          setJoinSheets(current => { const next = [...current]; next[index] = value; return next })
        }} /></label>}
      </div>)}
      {outputNames.length ? outputNames.map(outputName => <label key={outputName}>Expected synthetic output {outputName} (CSV) <input type="file" accept=".csv" disabled={busy} onChange={event => {
        const file = event.target.files?.[0] || null
        setExpectedOutputs(current => ({ ...current, [outputName]: file })); setSynthetic(false)
      }} /></label>) : <label>Expected synthetic output <input type="file" accept=".csv,.xlsx" disabled={busy} onChange={event => {
        setExpected(event.target.files?.[0] || null); setSynthetic(false)
      }} /></label>}
      <label>Optional column mapping as JSON (workflow name to example input name)
        <textarea value={mapping} disabled={busy} placeholder={'{"Customer ID":"ID"}'} onChange={event => setMapping(event.target.value)} />
      </label>
      <label><input type="checkbox" checked={expectedBlocked} disabled={busy} onChange={event => setExpectedBlocked(event.target.checked)} /> Expect data-quality rules to stop this example</label>
      <label><input type="checkbox" checked={synthetic} disabled={busy} onChange={event => setSynthetic(event.target.checked)} /> I confirm these files contain synthetic data.</label>
      <button disabled={busy || !synthetic || !name.trim()} onClick={saveCase}>Save test case</button>
    </div>}
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {!cases.length && <p>No test cases saved for this workflow family.</p>}
    {cases.map(item => <div key={item.id}>
      <strong>{item.name}</strong> · {item.input_format.toUpperCase()} · {item.join_count} join input(s)
      {item.expected_blocked && ' · expects a quality stop'}
      <button disabled={busy || workflow.status === 'archived'} onClick={() => runCase(item)}>Run on version {workflow.version}</button>
      <button disabled={busy} onClick={() => deleteCase(item)}>Delete</button>
      {results[item.id] && <div role="status">
        <strong>{results[item.id].passed ? 'Passed' : 'Failed'}</strong>
        {results[item.id].error && <p>{results[item.id].error}</p>}
        {results[item.id].sheets_match === false && <p>Worksheet names or order do not match.</p>}
        {results[item.id].quality_blocked !== undefined && <p>Quality stop: {results[item.id].quality_blocked ? 'yes' : 'no'}; expected: {results[item.id].expected_blocked ? 'yes' : 'no'}.</p>}
        {results[item.id].quality_findings?.map((finding, index) => <div key={index}>
          <p>{finding.message} ({finding.severity})</p>
          {finding.type === 'financial_match' && <FinancialMatchCounts counts={finding.counts} />}
        </div>)}
        {results[item.id].checks?.map(check => <div key={check.table}>
          <p>{check.table}: {check.columns_match ? 'columns match' : 'columns differ'}; rows {check.actual_rows} actual / {check.expected_rows} expected; {check.different_cells} different cell(s).</p>
          {check.sample_cells.length > 0 && <p>First differences (row, column): {check.sample_cells.map(cell => `${cell.row}, ${cell.column}`).join('; ')}.</p>}
        </div>)}
      </div>}
    </div>)}
  </details>
}
