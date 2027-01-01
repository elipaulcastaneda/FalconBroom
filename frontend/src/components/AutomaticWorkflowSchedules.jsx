import React, { useEffect, useState } from 'react'
import { BACKEND } from '../config'
import { workflowOperations } from '../workflowOperations.mjs'
import { workflowHistoryTarget } from '../workflowPresentation.mjs'
import {
  chooseLocalDeliveryFolderForHelper,
  chooseLocalFileForHelper,
  chooseLocalSQLiteDatabaseForHelper,
  chooseLocalFolderForHelper,
  getLocalFolderHelperFiles,
  getLocalFolderHelperFolders,
  getLocalFolderHelperDeliveryFolders,
  getLocalFolderHelperStatus,
  getLocalSQLiteHelperDatabases,
  getLocalSQLiteHelperTables,
  pairLocalFolderHelper,
  removeLocalFolderHelperFile,
  removeLocalFolderHelperDeliveryFolder,
  removeLocalFolderHelperFolder,
  removeLocalSQLiteHelperDatabase,
  snapshotLocalSQLiteHelperTable,
  unpairLocalFolderHelper,
} from '../localFolderHelper.mjs'

function validatePassphrase(password, confirmation) {
  if (Array.from(password).length < 20 || new TextEncoder().encode(password).length > 1024) throw new Error('Use a passphrase of at least 20 characters and at most 1024 UTF-8 bytes.')
  if (password !== confirmation) throw new Error('The passphrases do not match.')
}

function requireLocalBackend() {
  if (!window.__FALCONBROOM_CONTROL_URL) throw new Error('Remembering a passphrase requires the local desktop backend.')
  const control = new URL(window.__FALCONBROOM_CONTROL_URL)
  if (control.protocol !== 'http:' || control.hostname !== '127.0.0.1' || new URL(BACKEND).origin !== control.origin) {
    throw new Error('Passphrases can only be sent to the local desktop backend.')
  }
}

function RetentionReview({ schedule, request, jsonRequest, onRetentionChanged }) {
  const [mode, setMode] = useState('age')
  const [value, setValue] = useState('30')
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const context = JSON.stringify([mode, value])
  const endpoint = `${BACKEND}/desktop/reusable-workflows/retention`
  const settings = { schedule_id: schedule.id, mode, value: Number(value) }

  async function load() {
    const result = await jsonRequest(request, `${endpoint}/preview`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings),
    })
    setPreview({ context, candidates: result.candidates })
  }

  async function review() {
    setBusy(true)
    setError('')
    try { await load() } catch (err) { setError(err.message || String(err)) } finally { setBusy(false) }
  }

  async function remove(item) {
    if (!window.confirm(`Permanently delete this ${item.kind === 'run' ? 'run and its vault output' : 'encrypted input snapshot'}?\n\n${item.identifier}\n\nOriginal files, delivered copies and backups are not erased.`)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/remove`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...settings, kind: item.kind, identifier: item.identifier, confirm: true }),
      })
      await load()
      await onRetentionChanged()
    } catch (err) { setError(err.message || String(err)) } finally { setBusy(false) }
  }

  return <details>
    <summary>Review retention cleanup</summary>
    <p>Nothing is deleted automatically. Review each candidate separately. Referenced items, active inputs and recent reviews are protected. Only snapshots recorded by this version are listed; older snapshots are not automatically discovered.</p>
    <label>Review <select value={mode} disabled={busy} onChange={event => setMode(event.target.value)}>
      <option value="age">Items at least this many days old</option>
      <option value="count">Items beyond the newest count</option>
    </select></label>
    <input aria-label={mode === 'age' ? 'Minimum age in days' : 'Number of newest items to keep'} type="number" min="1" max="10000" value={value} disabled={busy} onChange={event => setValue(event.target.value)} />
    <p>For count, runs and input snapshots are counted separately. Original business files, external copies and backups are never removed. Deletion is not secure erasure.</p>
    <button disabled={busy || !Number.isInteger(Number(value)) || Number(value) < 1 || Number(value) > 10000} onClick={review}>Preview candidates</button>
    {error && <p role="alert">{error}</p>}
    {preview?.context === context && (preview.candidates.length ? <ul>{preview.candidates.map(item => <li key={`${item.kind}-${item.identifier}`}>
      {item.kind === 'run' ? 'Completed run and output' : 'Encrypted input snapshot'}: {item.identifier} · {new Date(item.at).toLocaleString()}
      {item.blocked ? ` — protected: ${item.blocked}` : <button disabled={busy} onClick={() => remove(item)}>Delete after confirmation</button>}
    </li>)}</ul> : <p>No candidates match these settings.</p>)}
  </details>
}

function ReconciliationReview({ schedule, request, jsonRequest, onSchedulesChanged }) {
  const [scope, setScope] = useState('file')
  const [key, setKey] = useState('')
  const [runs, setRuns] = useState([])
  const [runId, setRunId] = useState('')
  const [removeFile, setRemoveFile] = useState('')
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ledger = schedule.reconciliation
  const chosenScope = ledger?.scope || scope
  const chosenKey = ledger?.key || key
  const context = JSON.stringify([chosenScope, chosenKey, runId, removeFile])
  const endpoint = `${BACKEND}/desktop/reusable-workflows/automatic-schedules/${encodeURIComponent(schedule.id)}/ledger`

  async function loadRuns() {
    setBusy(true)
    setError('')
    try {
      const result = await jsonRequest(request, `${BACKEND}/desktop/reusable-workflows/history`)
      setRuns(result.history.filter(run => run.automatic_schedule_id === schedule.id && run.status === 'completed' && !run.output_manifest))
    } catch (err) { setError(err.message || String(err)) } finally { setBusy(false) }
  }

  async function review() {
    setBusy(true)
    setError('')
    setPreview(null)
    try {
      const result = await jsonRequest(request, `${endpoint}/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: chosenScope, key: chosenKey, run_id: runId || null, remove_file: removeFile || null }),
      })
      setPreview({ ...result, context })
    } catch (err) { setError(err.message || String(err)) } finally { setBusy(false) }
  }

  async function commit() {
    if (!window.confirm('Commit the previewed ledger changes? Original inputs and run outputs will not be modified.')) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/commit`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: preview.token, confirm: true }),
      })
      setPreview(null)
      setRunId('')
      setRemoveFile('')
      onSchedulesChanged()
    } catch (err) { setError(err.message || String(err)) } finally { setBusy(false) }
  }

  return <details>
    <summary>Reconciliation ledger</summary>
    <p>Compare a completed non-branched output to this schedule’s encrypted ledger. Changes are never committed automatically. Each file is a whole snapshot; removing a file requires explicit review. Limit: 200 inputs and 10,000 rows total. Output columns must remain identical.</p>
    <label>Key column <input value={chosenKey} disabled={busy || !!ledger} onChange={event => setKey(event.target.value)} /></label>
    <label>Key scope <select value={chosenScope} disabled={busy || !!ledger} onChange={event => setScope(event.target.value)}>
      <option value="file">Unique within each input</option><option value="global">Unique across all inputs</option>
    </select></label>
    <p>The key and scope cannot be changed after the first commit. A global key cannot occur in two inputs; remove it from its previous input first.</p>
    <button disabled={busy} onClick={loadRuns}>Load completed runs</button>
    <label>Run <select value={runId} disabled={busy} onChange={event => { setRunId(event.target.value); setRemoveFile('') }}>
      <option value="">Choose a run</option>{runs.map(run => <option key={run.id} value={run.id}>{run.id} · {new Date(run.finished_at).toLocaleString()} {run.automatic_input_names?.[0] || ''}</option>)}
    </select></label>
    {ledger?.files.length > 0 && <label>Or remove an input from the ledger <select value={removeFile} disabled={busy} onChange={event => { setRemoveFile(event.target.value); setRunId('') }}>
      <option value="">Choose an input</option>{ledger.files.map(file => <option key={file} value={file}>{file}</option>)}
    </select></label>}
    <button disabled={busy || !chosenKey || (!runId && !removeFile)} onClick={review}>Preview ledger changes</button>
    {error && <p role="alert">{error}</p>}
    {preview?.context === context && <div>
      <p>Input: {preview.file}. Added: {preview.counts.added_rows}; changed: {preview.counts.changed_rows}; removed: {preview.counts.removed_rows}; unchanged: {preview.counts.unchanged_rows}.</p>
      <button disabled={busy} onClick={commit}>Commit after confirmation</button>
    </div>}
    {browserMode && kind === 'helper_file' && <div>
      <label>Exact monitored local file
        <select value={selected.helper_file_id || ''} disabled={busy} onChange={event =>
          updateInput(index, {
            helper_device_id: helperStatus?.device_id,
            helper_file_id: event.target.value,
          })}>
          <option value="">Choose a helper file</option>
          {helperFiles.map(file => <option key={file.id} value={file.id}>{file.name}</option>)}
        </select>
      </label>
      <label>Sample from the account vault
        <select value={selected.sample_path || currentInputs[index]?.path || ''} disabled={busy} onChange={event =>
          updateInput(index, { sample_path: event.target.value, path: event.target.value, sheet: '' })}>
          <option value="">Choose a sample file</option>
          {currentInputs[index]?.path && <option value={currentInputs[index].path}>{currentInputs[index].path.split(/[\\/]/).pop()}</option>}
          {browserVaultFiles.map((file, fileIndex) => <option key={`${file.path}-${fileIndex}`} value={file.path}>{file.name}</option>)}
        </select>
      </label>
      <p>The helper uploads a new snapshot when this exact file changes and remains stable. You can select one registered file for each workflow input; all files must use this paired helper. Large mode accepts one CSV/TSV input only.</p>
    </div>}
  </details>
}

function SchemaApproval({ schedule, request, jsonRequest, onSchedulesChanged }) {
  const [review, setReview] = useState(null)
  const [columnMapping, setColumnMapping] = useState({})
  const [allowExtra, setAllowExtra] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const endpoint = `${BACKEND}/desktop/reusable-workflows/automatic-schedules/${encodeURIComponent(schedule.id)}`

  async function loadReview() {
    setBusy(true)
    setError('')
    try {
      const result = await jsonRequest(request, `${endpoint}/schema-review`, { method: 'POST' })
      setReview(result)
      setColumnMapping(Object.fromEntries(result.inputs[0].expected_columns.map(key => [
        key, schedule.column_mapping?.[key] && result.inputs[0].columns.includes(schedule.column_mapping[key])
          ? schedule.column_mapping[key] : '',
      ])))
      setAllowExtra(false)
      setConfirm(false)
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function approve() {
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/schema-approve`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ review_token: review.review_token, column_mapping: columnMapping, allow_extra_columns: allowExtra, confirm }),
      })
      setReview(null)
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  return <section aria-label="Schema approval">
    <p role="alert">Input schema or file format changed. Approval is required before this schedule can run again.</p>
    {!review ? <button disabled={busy} onClick={loadReview}>Review changed input schema</button> : <div>
      {review.inputs.map((input, index) => {
        const previousColumns = schedule.input_columns?.[index] || []
        const previousFormat = schedule.input_formats?.[index] || 'not recorded'
        return <fieldset key={index}>
          <legend>Input {index + 1}{review.folder_input ? ` — ${review.folder_input}` : review.connected_run_id ? ` — connected run ${review.connected_run_id}` : ''}</legend>
          <div>Format: {previousFormat} → {input.format}</div>
          <div>Removed columns: {previousColumns.filter(column => !input.columns.includes(column)).join(', ') || 'none'}</div>
          <div>Added columns: {input.columns.filter(column => !previousColumns.includes(column)).join(', ') || 'none'}</div>
          <div>Current columns: {input.columns.join(', ') || 'none'}</div>
          {index === 0 && input.expected_columns.map(name => <label key={name}>
            Workflow column “{name}”
            <select value={columnMapping[name] || ''} disabled={busy} onChange={event => {
              setColumnMapping(current => ({ ...current, [name]: event.target.value }))
              setConfirm(false)
            }}>
              <option value="">Choose input column</option>
              {input.columns.map(column => <option key={column} value={column}>
                {column}{input.suggestions[name]?.suggested === column ? ` (suggested: ${input.suggestions[name].confidence})` : ''}
              </option>)}
            </select>
          </label>)}
          {index > 0 && <p>Saved join keys must still exist. Incompatible joins cannot be remapped here; update and approve a new workflow version.</p>}
        </fieldset>
      })}
      <label><input type="checkbox" checked={allowExtra} disabled={busy} onChange={event => { setAllowExtra(event.target.checked); setConfirm(false) }} />
        Approve additional columns to flow into the output</label>
      <label><input type="checkbox" checked={confirm} disabled={busy} onChange={event => setConfirm(event.target.checked)} />
        I reviewed these formats, columns and mappings and approve them for future runs</label>
      <button disabled={busy || !confirm} onClick={approve}>Approve schema</button>
      <button disabled={busy} onClick={() => setReview(null)}>Cancel review</button>
    </div>}
    {error && <p role="alert">{error}</p>}
  </section>
}

export default function AutomaticWorkflowSchedules({ workflow, currentInputs, mapping, request, jsonRequest, revision, onSchedulesChanged, onRetentionChanged, setSchedulePassphrase, schedulePassphrases, history, webMode = false, browserMode = false, helperAccountId = '', browserNotificationError = '', onBrowserNotificationsChange }) {
  const [schedules, setSchedules] = useState([])
  const [schedulesLoaded, setSchedulesLoaded] = useState(false)
  const [scheduleLoadError, setScheduleLoadError] = useState('')
  const [inputs, setInputs] = useState([])
  const [browserVaultFiles, setBrowserVaultFiles] = useState([])
  const [helperStatus, setHelperStatus] = useState(null)
  const [helperFiles, setHelperFiles] = useState([])
  const [helperFolders, setHelperFolders] = useState([])
  const [helperDatabases, setHelperDatabases] = useState([])
  const [helperDeliveryFolders, setHelperDeliveryFolders] = useState([])
  const [helperError, setHelperError] = useState('')
  const [helperBusy, setHelperBusy] = useState(false)
  const [firstDue, setFirstDue] = useState('')
  const [interval, setIntervalDays] = useState('7')
  const [scheduleMode, setScheduleMode] = useState('interval')
  const [calendarDate, setCalendarDate] = useState('')
  const [calendarTime, setCalendarTime] = useState('09:00')
  const [calendarZone, setCalendarZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || '')
  const [calendarKind, setCalendarKind] = useState('weekly')
  const [weekdays, setWeekdays] = useState([0, 1, 2, 3, 4])
  const [monthDay, setMonthDay] = useState('last')
  const [calendarPreview, setCalendarPreview] = useState(null)
  const [delivery, setDelivery] = useState(false)
  const [folder, setFolder] = useState('')
  const [folderIdentity, setFolderIdentity] = useState(null)
  const [helperDeliveryFolderId, setHelperDeliveryFolderId] = useState('')
  const [deliveryFormat, setDeliveryFormat] = useState('plaintext')
  const [deliveryOutputs, setDeliveryOutputs] = useState([])
  const [password, setPassword] = useState('')
  const [passwordConfirmation, setPasswordConfirmation] = useState('')
  const [rememberPassphrase, setRememberPassphrase] = useState(false)
  const [sessionPasswords, setSessionPasswords] = useState({})
  const [allowExtra, setAllowExtra] = useState(false)
  const [largeCsvInputs, setLargeCsvInputs] = useState(false)
  const [warnUnmatched, setWarnUnmatched] = useState(false)
  const [freshnessHours, setFreshnessHours] = useState('')
  const [incrementalKey, setIncrementalKey] = useState('')
  const [overviewFilter, setOverviewFilter] = useState('all')
  const [connectionUpstream, setConnectionUpstream] = useState('')
  const [connectionDownstream, setConnectionDownstream] = useState('')
  const [connectionOutput, setConnectionOutput] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const endpoint = `${BACKEND}/desktop/reusable-workflows/automatic-schedules`
  const templates = workflow?.join_template ? [workflow.join_template, ...(workflow.additional_join_templates || [])] : []
  const calendar = { timezone: calendarZone.trim(), start_date: calendarDate, time: calendarTime, kind: calendarKind,
    ...(calendarKind === 'weekly' ? { weekdays } : { day: monthDay === 'last' ? 'last' : Number(monthDay) }) }
  const calendarContext = JSON.stringify(calendar)
  const confirmationContext = JSON.stringify([workflow?.id, currentInputs, mapping, inputs, firstDue, interval, scheduleMode, calendarContext, delivery, folder, folderIdentity, helperDeliveryFolderId, deliveryFormat, deliveryOutputs, rememberPassphrase, allowExtra, largeCsvInputs, warnUnmatched, freshnessHours, incrementalKey])
  const confirmed = confirm === confirmationContext
  const overview = workflowOperations(schedules)
  const visibleSchedules = overview.entries.filter(entry =>
    overviewFilter === 'all' || (overviewFilter === 'due' ? entry.overdue : entry[overviewFilter]))

  async function refreshLocalHelper() {
    try {
      const status = await getLocalFolderHelperStatus()
      setHelperStatus(status)
      if (status.paired) {
        const [fileResult, folderResult, databaseResult, deliveryFolderResult] = await Promise.all([
          getLocalFolderHelperFiles(),
          getLocalFolderHelperFolders(),
          getLocalSQLiteHelperDatabases(),
          getLocalFolderHelperDeliveryFolders(),
        ])
        setHelperFiles(fileResult.files || [])
        setHelperFolders(folderResult.folders || [])
        setHelperDatabases(databaseResult.databases || [])
        setHelperDeliveryFolders(deliveryFolderResult.folders || [])
      } else {
        setHelperFiles([])
        setHelperFolders([])
        setHelperDatabases([])
        setHelperDeliveryFolders([])
      }
      setHelperError('')
    } catch (error) {
      setHelperStatus(null)
      setHelperFiles([])
      setHelperFolders([])
      setHelperDatabases([])
      setHelperDeliveryFolders([])
      setHelperError(error.message || String(error))
    }
  }

  useEffect(() => {
    if (browserMode) refreshLocalHelper()
  }, [browserMode])

  async function pairHelper() {
    setHelperBusy(true)
    setHelperError('')
    try {
      await pairLocalFolderHelper(helperAccountId, 'This computer')
      await refreshLocalHelper()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function addHelperFolder() {
    setHelperBusy(true)
    setHelperError('')
    try {
      const result = await chooseLocalFolderForHelper()
      if (!result.cancelled) await refreshLocalHelper()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function addHelperDeliveryFolder() {
    setHelperBusy(true)
    setHelperError('')
    try {
      const result = await chooseLocalDeliveryFolderForHelper()
      if (!result.cancelled) await refreshLocalHelper()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function removeHelperDeliveryFolder(folder) {
    if (!window.confirm(`Remove "${folder.name}" as a scheduled output destination? Schedules using it will pause; queued outputs remain available on the helper.`)) return
    setHelperBusy(true)
    setHelperError('')
    try {
      await removeLocalFolderHelperDeliveryFolder(folder.id)
      await refreshLocalHelper()
      onSchedulesChanged()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function addHelperFile() {
    setHelperBusy(true)
    setHelperError('')
    try {
      const result = await chooseLocalFileForHelper()
      if (!result.cancelled) await refreshLocalHelper()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function removeHelperFile(file) {
    if (!window.confirm(`Remove "${file.name}" from this helper? Schedules using it will be paused; already queued inputs remain in your account vault.`)) return
    setHelperBusy(true)
    setHelperError('')
    try {
      await removeLocalFolderHelperFile(file.id)
      await refreshLocalHelper()
      onSchedulesChanged()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function addHelperSQLiteDatabase() {
    setHelperBusy(true)
    setHelperError('')
    try {
      const result = await chooseLocalSQLiteDatabaseForHelper()
      if (!result.cancelled) await refreshLocalHelper()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function removeHelperSQLiteDatabase(database) {
    if (!window.confirm(`Remove "${database.name}" from this helper? Schedules using it will be paused; queued table snapshots remain in your account vault.`)) return
    setHelperBusy(true)
    setHelperError('')
    try {
      await removeLocalSQLiteHelperDatabase(database.id)
      await refreshLocalHelper()
      onSchedulesChanged()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function removeHelperFolder(folder) {
    if (!window.confirm(`Remove "${folder.name}" from this helper? Schedules using it will be paused; already queued inputs remain in your account vault.`)) return
    setHelperBusy(true)
    setHelperError('')
    try {
      await removeLocalFolderHelperFolder(folder.id)
      await refreshLocalHelper()
      onSchedulesChanged()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function revokeHelper() {
    if (!helperStatus?.device_id || !window.confirm('Revoke this computer’s helper pairing? Its local schedules will be paused and its access to your account will stop.')) return
    setHelperBusy(true)
    setHelperError('')
    try {
      await jsonRequest(request, `${BACKEND}/desktop/local-folder-helper/devices/${encodeURIComponent(helperStatus.device_id)}/revoke`, { method: 'POST' })
      await unpairLocalFolderHelper()
      await refreshLocalHelper()
      onSchedulesChanged()
    } catch (error) {
      setHelperError(error.message || String(error))
    } finally {
      setHelperBusy(false)
    }
  }

  async function previewCalendar() {
    setBusy(true)
    setError('')
    try {
      const result = await jsonRequest(request, `${endpoint}/calendar-preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ calendar }),
      })
      setCalendarPreview({ context: calendarContext, upcoming: result.upcoming })
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    let active = true
    setSchedulesLoaded(false)
    setScheduleLoadError('')
    jsonRequest(request, endpoint).then(result => {
      if (active) {
        setSchedules(result.schedules)
        setSchedulesLoaded(true)
      }
    }).catch(err => {
      if (active) {
        const message = err?.message || String(err)
        setScheduleLoadError(message)
        setError(message)
      }
    })
    return () => { active = false }
  }, [request, jsonRequest, endpoint, revision])

  function updateInput(index, changes) {
    setInputs(current => {
      const next = [...current]
      next[index] = { ...next[index], ...changes }
      return next
    })
    setConfirm(false)
  }

  async function chooseInput(index) {
    try {
      const chosen = await window.__TAURI_INTERNALS__.invoke('choose_workflow_input_file')
      if (chosen) updateInput(index, { path: chosen, sheet: '' })
    } catch (err) {
      setError(String(err))
    }
  }

  async function chooseSQLite(index) {
    setBusy(true)
    setError('')
    try {
      const path = await window.__TAURI_INTERNALS__.invoke('choose_workflow_sqlite_file')
      if (!path) return
      const { tables } = await jsonRequest(request, `${endpoint}/inspect-sqlite`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
      })
      updateInput(index, { path, tables, tableName: '', sheet: '' })
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function chooseInputFolder(index) {
    setBusy(true)
    setError('')
    try {
      const chosen = await window.__TAURI_INTERNALS__.invoke('choose_workflow_folder')
      if (!chosen) return
      const { identity } = await jsonRequest(request, `${endpoint}/inspect-folder`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_folder: chosen }),
      })
      updateInput(index, { path: chosen, folderIdentity: identity })
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function uploadBrowserFiles(fileList) {
    const files = Array.from(fileList || [])
    if (!files.length) return
    const recognized = files.filter(file => /\.(csv|tsv|json|parquet|xlsx)$/i.test(file.name))
    const supported = recognized.filter(file => file.size <= 20 * 1024 * 1024)
    const largeFiles = recognized.filter(file => file.size > 20 * 1024 * 1024)
    const skipped = files.filter(file => !recognized.includes(file))
    if (!supported.length) {
      setError(largeFiles.length
        ? `Files over 20 MiB require the large CSV/TSV upload control: ${largeFiles.map(file => file.name).join(', ')}.`
        : skipped.length ? `No supported files selected. Skipped: ${skipped.map(file => file.name).join(', ')}.` : 'Choose CSV, TSV, JSON, Parquet, or XLSX files.')
      return
    }
    setBusy(true)
    setError('')
    setMessage('')
    const uploaded = []
    const failures = []
    try {
      for (const file of supported) {
        try {
          const form = new FormData()
          form.append('file', file, file.name.split(/[\\/]/).pop())
          const response = await request(`${BACKEND}/upload`, { method: 'POST', body: form })
          if (!response.ok) {
            let detail = ''
            try { detail = (await response.json())?.detail || '' } catch {}
            throw new Error(detail || `Upload failed (${response.status})`)
          }
          const result = await response.json()
          if (typeof result.path !== 'string' || !result.path) throw new Error('Upload returned no vault path.')
          uploaded.push({ path: result.path, name: result.name || file.name })
        } catch (error) {
          failures.push(`${file.name}: ${error.message || String(error)}`)
        }
      }
      if (uploaded.length) {
        setBrowserVaultFiles(current => [...current, ...uploaded])
        setInputs(current => {
          const next = [...current]
          const firstVaultInput = next.findIndex(input => (input?.kind || 'vault') === 'vault' && !input?.path)
          const targetIndex = firstVaultInput < 0 ? 0 : firstVaultInput
          next[targetIndex] = { ...next[targetIndex], kind: 'vault', path: uploaded[0].path }
          return next
        })
      }
      const details = [
        uploaded.length ? `Uploaded ${uploaded.length} file(s) to the account vault.` : '',
        skipped.length ? `Skipped unsupported files: ${skipped.map(file => file.name).join(', ')}.` : '',
        largeFiles.length ? `Skipped files over 20 MiB: ${largeFiles.map(file => file.name).join(', ')}. Use the large CSV/TSV upload control for those files.` : '',
        failures.length ? `Upload failures: ${failures.join('; ')}.` : '',
      ].filter(Boolean).join(' ')
      setMessage(details)
      if (!uploaded.length && failures.length) setError(details)
    } finally {
      setBusy(false)
    }
  }

  async function uploadLargeBrowserFile(file) {
    if (!workflow?.id) {
      setError('Choose an approved workflow before uploading a large CSV/TSV input.')
      return
    }
    if (!file || !/\.(csv|tsv)$/i.test(file.name)) {
      setError('Choose a CSV or TSV file.')
      return
    }
    if (!file.size) {
      setError('Choose a non-empty CSV or TSV file.')
      return
    }
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const response = await request(
        `${BACKEND}/desktop/reusable-workflows/${encodeURIComponent(workflow.id)}/upload-large-input`,
        {
          method: 'POST',
          headers: { 'X-FalconBroom-Filename': encodeURIComponent(file.name) },
          body: file,
        },
      )
      if (!response.ok) {
        let detail = ''
        try { detail = (await response.json())?.detail || '' } catch {}
        throw new Error(detail || `Large input upload failed (${response.status})`)
      }
      const result = await response.json()
      if (typeof result.path !== 'string' || !result.path) throw new Error('Upload returned no vault path.')
      const uploaded = { path: result.path, name: result.name || file.name }
      setBrowserVaultFiles(current => [...current.filter(item => item.path !== uploaded.path), uploaded])
      setInputs(current => {
        const next = [...current]
        const targetIndex = next.findIndex(input =>
          (input?.kind || 'vault') === 'vault' && !input?.path)
        next[targetIndex < 0 ? 0 : targetIndex] = { ...next[targetIndex < 0 ? 0 : targetIndex], kind: 'vault', path: uploaded.path }
        return next
      })
      setMessage(`Uploaded ${file.name} to the encrypted account vault. Enable large CSV/TSV mode when configuring this schedule.`)
    } catch (error) {
      setError(error.message || String(error))
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const due = scheduleMode === 'calendar' ? new Date() : new Date(firstDue)
      if (scheduleMode === 'interval' && (!firstDue || Number.isNaN(due.getTime()))) throw new Error('Choose a valid first run time.')
      if (scheduleMode === 'calendar' && calendarPreview?.context !== calendarContext) throw new Error('Preview the current calendar schedule before saving.')
      const selectedInputs = Array.from({ length: templates.length + 1 }, (_, index) => {
        const selected = inputs[index] || {}
        const kind = selected.kind || 'vault'
        const path = kind === 'vault'
          ? selected.path || currentInputs[index]?.path
          : kind === 'helper_folder' || kind === 'helper_file' || kind === 'helper_sqlite'
            ? selected.sample_path || selected.path || currentInputs[index]?.path
            : selected.path
        if (!path) throw new Error(`Choose input ${index + 1}.`)
        if (kind === 'helper_folder' && (
          !helperStatus?.device_id || selected.helper_device_id !== helperStatus.device_id
          || !helperFolders.some(folder => folder.id === selected.helper_folder_id)
        )) {
          throw new Error(`Choose a folder from the paired helper for input ${index + 1}.`)
        }
        if (kind === 'helper_sqlite' && (
          !helperStatus?.device_id || selected.helper_device_id !== helperStatus.device_id
          || !helperDatabases.some(database => database.id === selected.helper_database_id)
          || !selected.table_name || !selected.sample_path
        )) {
          throw new Error(`Choose a paired SQLite database, table, and uploaded sample for input ${index + 1}.`)
        }
        if (kind === 'helper_file' && (
          !helperStatus?.device_id || selected.helper_device_id !== helperStatus.device_id
          || !helperFiles.some(file => file.id === selected.helper_file_id)
          || !selected.sample_path
        )) {
          throw new Error(`Choose a registered local file and uploaded sample for input ${index + 1}.`)
        }
        if (kind === 'folder' && (!selected.folderIdentity || !currentInputs[index]?.path)) {
          throw new Error(`Choose a folder and upload a sample for input ${index + 1}.`)
        }
        if (kind === 'sqlite' && !selected.tableName) throw new Error(`Choose a SQLite table for input ${index + 1}.`)
        if (kind === 'helper_folder') return {
          kind, path, sample_path: path, helper_device_id: selected.helper_device_id,
          helper_folder_id: selected.helper_folder_id,
          sheet_name: (selected.sheet ?? currentInputs[index]?.sheet ?? '').trim() || null,
        }
        if (kind === 'helper_sqlite') return {
          kind, path, sample_path: path, helper_device_id: selected.helper_device_id,
          helper_database_id: selected.helper_database_id, table_name: selected.table_name,
          sheet_name: null,
        }
        if (kind === 'helper_file') return {
          kind, path, sample_path: path, helper_device_id: selected.helper_device_id,
          helper_file_id: selected.helper_file_id,
          sheet_name: (selected.sheet ?? currentInputs[index]?.sheet ?? '').trim() || null,
        }
        return { kind, path, sheet_name: (selected.sheet ?? currentInputs[index]?.sheet ?? '').trim() || null,
          ...(kind === 'sqlite' ? { table_name: selected.tableName } : {}),
          ...(kind === 'folder' ? { folder_identity: selected.folderIdentity, sample_path: currentInputs[index].path } : {}) }
      })
      if (selectedInputs.some(input => input.kind === 'helper_folder')
          && selectedInputs.some(input => input.kind !== 'helper_folder')) {
        throw new Error('All inputs in a local-folder schedule must use folders from this paired helper.')
      }
      if (delivery && browserMode && (
        !helperStatus?.device_id
        || !helperDeliveryFolders.some(item => item.id === helperDeliveryFolderId)
      )) throw new Error('Choose a scheduled-output folder registered on the paired local helper.')
      if (delivery && !browserMode && (!folder || !folderIdentity)) throw new Error('Choose and verify a local delivery folder.')
      if (delivery && workflow.branch_graph && !deliveryOutputs.length) throw new Error('Choose at least one named output for delivery.')
      if (delivery && deliveryFormat === 'encrypted_zip') validatePassphrase(password, passwordConfirmation)
      if (delivery && browserMode && deliveryFormat === 'encrypted_zip' && !rememberPassphrase) {
        throw new Error('Browser scheduled encrypted delivery needs the passphrase stored encrypted in the account workspace.')
      }
      const remember = delivery && deliveryFormat === 'encrypted_zip' && rememberPassphrase
      if (remember && !browserMode) requireLocalBackend()
      const columnMapping = Object.fromEntries(Object.entries(mapping).filter(([, value]) => value))
      if (freshnessHours && (!Number.isInteger(Number(freshnessHours)) || Number(freshnessHours) < 1 || Number(freshnessHours) > 8760)) {
        throw new Error('Freshness must be a whole number between 1 and 8760 hours.')
      }
      const result = await jsonRequest(request, endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_id: workflow.id, inputs: selectedInputs, column_mapping: columnMapping,
          first_due: due.toISOString(), interval_days: Number(interval), ...(scheduleMode === 'calendar' ? { calendar } : {}),
          output_folder: delivery && !browserMode ? folder : null,
          output_folder_identity: delivery && !browserMode ? folderIdentity : null,
          helper_delivery_device_id: delivery && browserMode ? helperStatus.device_id : null,
          helper_delivery_folder_id: delivery && browserMode ? helperDeliveryFolderId : null,
          delivery_format: delivery ? deliveryFormat : 'plaintext', delivery_outputs: delivery ? deliveryOutputs : [], allow_extra_columns: allowExtra, warn_unmatched_joins: warnUnmatched && templates.length > 0,
          large_csv_inputs: largeCsvInputs,
          incremental_key: workflow.branch_graph ? null : incrementalKey.trim() || null,
          freshness_hours: freshnessHours ? Number(freshnessHours) : null, confirm: confirmed,
          ...(remember ? { remember_passphrase: true, passphrase: password } : {}) }),
      })
      if (delivery && deliveryFormat === 'encrypted_zip') {
        if (!remember) setSchedulePassphrase(result.schedule.id, password)
        setPassword('')
        setPasswordConfirmation('')
        setRememberPassphrase(false)
      }
      setConfirm(false)
      setMessage(result.quality_blocked
        ? 'Schedule saved. The selected input currently fails a blocking quality rule; the automatic run will stop unless the input is corrected.'
        : 'Automatic schedule saved.')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function change(schedule, action) {
    if (action === 'remove' && !window.confirm('Remove this automatic schedule and its reconciliation and change-report ledgers? Run history, outputs and input snapshots remain. Its retention review will no longer be available.')) return
    if (action === 'skip' && !window.confirm('Skip the due occurrence? The schedule will remain paused until you resume it.')) return
    if (action === 'mark-processed' && !window.confirm('Mark this input set as processed without running it again? Check history and delivery first; an unfinished run will not be retried.')) return
    if (action === 'retry-input' && !window.confirm('Retry this input set? If the interrupted run completed, this can produce duplicate outputs or deliveries. Check history first.')) return
    if (action === 'retry-connection' && !window.confirm('Review the connected run in history first. If it completed, the app will record it instead of running it again; otherwise the queued input will be retried. Continue?')) return
    if (action === 'enable-notifications') {
      const platform = browserMode ? 'browser' : 'Windows'
      if (!window.confirm(`Allow generic ${platform} notifications for this schedule? They will not contain workflow names, filenames or row data.`)) return
    }
    setBusy(true)
    setError('')
    setMessage('')
    try {
      if (action === 'enable-notifications' && browserMode) {
        if (!onBrowserNotificationsChange) throw new Error('Browser notification settings are unavailable.')
        await onBrowserNotificationsChange(true)
      }
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/${action}`, {
        method: 'POST', ...(['mark-processed', 'retry-input', 'retry-connection', 'enable-notifications'].includes(action)
          ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ confirm: true }) } : {}),
      })
      if (action === 'remove') setSchedulePassphrase(schedule.id, '')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function connectionQueueAction(schedule, route, confirmation) {
    if (!window.confirm(confirmation)) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/connections/${route}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function skipLocalFolderInput(schedule, item) {
    if (!window.confirm(`Skip this monitored folder input set (${item.input_names.join(', ')})? It will not be run by this schedule.`)) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/local-folder-queue/${encodeURIComponent(item.id)}/skip`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      onSchedulesChanged()
    } catch (error) {
      setError(error.message || String(error))
    } finally {
      setBusy(false)
    }
  }

  async function connectSchedules() {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await jsonRequest(request, `${endpoint}/connections`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          upstream_schedule_id: connectionUpstream,
          downstream_schedule_id: connectionDownstream,
          output_name: connectionOutput || null,
          confirm: true,
        }),
      })
      setConnectionUpstream('')
      setConnectionDownstream('')
      setConnectionOutput('')
      setMessage('Workflow connection saved. Successful upstream runs will enter the downstream queue automatically.')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function disconnectSchedule(upstream, connection) {
    if (!window.confirm('Disconnect these workflows? Already queued downstream runs must be processed first.')) return
    setBusy(true)
    setError('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(upstream.id)}/connections/${encodeURIComponent(connection.id)}/remove`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true }),
      })
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function reauthorizeFolder(schedule) {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const chosen = await window.__TAURI_INTERNALS__.invoke('choose_workflow_folder')
      if (!chosen) return
      const { identity } = await jsonRequest(request, `${endpoint}/inspect-folder`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_folder: chosen }),
      })
      if (!window.confirm(`Authorize this folder for future scheduled delivery?\n\n${chosen}\nVolume: ${identity.volume}\nFolder ID: ${identity.file_id}`)) return
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/reauthorize-folder`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_folder: chosen, output_folder_identity: identity, confirm: true }),
      })
      setMessage('Delivery folder authorized. Resume the schedule when ready.')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function rememberExisting(schedule) {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const entry = sessionPasswords[schedule.id] || {}
      validatePassphrase(entry.password || '', entry.confirmation || '')
      requireLocalBackend()
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/remember-passphrase`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ passphrase: entry.password, confirm: true }),
      })
      setSchedulePassphrase(schedule.id, '')
      setSessionPasswords(current => ({ ...current, [schedule.id]: {} }))
      setMessage('Passphrase saved in the encrypted vault. Resume the schedule if it is paused.')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  async function forgetRemembered(schedule) {
    if (!window.confirm('Forget the saved passphrase? This does not change existing ZIP files or remove a session passphrase.')) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/forget-passphrase`, { method: 'POST' })
      setMessage('Saved passphrase forgotten. A session passphrase, if set, remains available until sign-out.')
      onSchedulesChanged()
    } catch (err) {
      setError(err.message || String(err))
    } finally {
      setBusy(false)
    }
  }

  return <>
    <section className="card workflow-operations" id="workflow-operations" aria-labelledby="workflow-operations-heading">
      <h2 id="workflow-operations-heading">Operations overview</h2>
      <p>Review automatic schedule status, upcoming checks and connected-workflow backlogs. <a href="#workflow-automatic">Manage automatic schedules</a>.</p>
      {scheduleLoadError ? <p role="alert">Could not load automatic schedules: {scheduleLoadError}</p>
        : !schedulesLoaded ? <p role="status">Loading automatic schedules…</p>
          : !schedules.length ? <p>No automatic schedules yet.</p> : <>
        <dl className="workflow-operations-metrics">
          <div><dt>Due now</dt><dd>{overview.due}</dd></div>
          <div><dt>Upcoming within 7 days</dt><dd>{overview.upcoming}</dd></div>
          <div><dt>Paused schedules</dt><dd>{overview.paused}</dd></div>
          <div><dt>Need attention</dt><dd>{overview.attention}</dd></div>
          <div><dt>Connected inputs queued</dt><dd>{overview.pending}</dd></div>
          <div><dt>Dead-letter items archived</dt><dd>{overview.deadLetters}</dd></div>
          <div><dt>Outbox items awaiting dispatch</dt><dd>{overview.outboxPending}</dd></div>
          <div><dt>Schedules with a successful run</dt><dd>{overview.successful}</dd></div>
        </dl>
        <p>Longest connected backlog age: {overview.entries.some(item => item.oldestBacklogAgeSeconds != null)
          ? `${Math.floor(overview.longestBacklogAgeSeconds / 3600)}h ${Math.floor((overview.longestBacklogAgeSeconds % 3600) / 60)}m`
          : 'none recorded'}. Due dates show scheduled checks, not a count of waiting files; warnings do not guarantee completeness.</p>
        <label>Show schedules <select value={overviewFilter} onChange={event => setOverviewFilter(event.target.value)}>
          <option value="all">All schedules</option><option value="attention">Attention and warnings</option>
          <option value="due">Due now</option><option value="upcoming">Upcoming within 7 days</option>
        </select></label>
        {visibleSchedules.length
          ? <ul className="workflow-operations-list">{visibleSchedules.map(({ schedule: item, overdue, attention, pending, deadLetters, outboxPending, oldestBacklogAgeSeconds }) => <li key={item.id}>
            <div className="workflow-operations-heading">
              <strong>{item.workflow_name} · version {item.workflow_version}</strong>
              <span className="workflow-status">{item.state}</span>
              {attention && <span className="workflow-status workflow-status-draft">Needs attention</span>}
            </div>
            <p><strong>{item.state === 'active' ? (overdue ? 'Due since' : 'Next check') : 'Scheduled time'}:</strong> {new Date(item.next_due).toLocaleString()}</p>
            {(pending > 0 || deadLetters > 0 || outboxPending > 0) && <p><strong>Connected work:</strong>
              {pending > 0 && ` ${pending} queued${oldestBacklogAgeSeconds != null ? ` (oldest ${Math.floor(oldestBacklogAgeSeconds / 3600)}h ${Math.floor((oldestBacklogAgeSeconds % 3600) / 60)}m)` : ''}.`}
              {deadLetters > 0 && ` ${deadLetters} dead-letter item(s) archived for review.`}
              {outboxPending > 0 && ` ${outboxPending} outbox item(s) awaiting dispatch.`}
            </p>}
            {Boolean(item.folder_pending || item.freshness_alert || item.last_relationship_warning || item.last_result?.quality_warnings) && <p><strong>Review:</strong>
              {item.folder_pending && ' Input needs review.'}
              {item.freshness_alert && ' Freshness warning.'}
              {item.last_relationship_warning && ' Relationship warning.'}
              {item.last_result?.quality_warnings > 0 && ` ${item.last_result.quality_warnings} quality warning(s).`}
            </p>}
            {item.last_result && <p><strong>Last result:</strong> {item.last_result.status} at {new Date(item.last_result.at).toLocaleString()}{item.last_result.message ? ` — ${item.last_result.message}` : ''}</p>}
            {item.last_success_at && <p><strong>Last success:</strong> {new Date(item.last_success_at).toLocaleString()}{item.last_duration_seconds != null ? ` (${item.last_duration_seconds}s)` : ''}</p>}
            <a href={`#automatic-schedule-${item.id}`} aria-label={`View schedule and actions for ${item.workflow_name}, version ${item.workflow_version}`}>View schedule and actions</a>
          </li>)}</ul> : <p>No schedules match this view.</p>}
      </>}
    </section>
    <section className="card" id="workflow-automatic">
    <h2>Automatic workflow schedules</h2>
    <p>Optional: an approved version runs only while this desktop app is open, you are signed in and online account verification succeeds. Missed times run once when available. A run already started may finish after sign-out. The saved version and selected column mappings do not change automatically.</p>
    <p>{webMode
      ? 'Schedules use uploaded account-owned vault inputs, with encrypted snapshots and outputs. Automatic checks run only while this browser app is open and signed in; continuous scheduling requires a persistent worker.'
      : 'Exact files are read at their selected paths. Folder inputs are scanned only at scheduled checks; originals are never changed. Successfully read local inputs are retained as encrypted snapshots; completed outputs are also stored in the account vault. Schema changes, blocking quality rules, errors or interruptions pause the schedule; inspect history before resuming. Warnings do not block runs.'}</p>
    <p>Connected runs are queued only after workflow completion, blocking quality checks and any configured change report pass. Optional delivery to a folder is not a connection success gate. Failed queued inputs remain reviewable; skipping archives them, and replay requires an explicit action.</p>
    {schedules.length > 1 && <fieldset>
      <legend>Connect automatic workflows</legend>
      <p>After workflow and configured change-report gates pass, a verified CSV output is queued for the downstream schedule's main input. The encrypted outbox retries dispatch after restart. Each connection is account-scoped, cycle-checked and runs automatically while the app is available. Folder, SQLite and large-file downstream schedules are not supported. The upstream schedule must have a successful run before connecting.</p>
      <label>Upstream schedule
        <select value={connectionUpstream} disabled={busy} onChange={event => {
          setConnectionUpstream(event.target.value)
          setConnectionOutput('')
        }}>
          <option value="">Choose schedule</option>{schedules.filter(item => item.state === 'active' && item.id !== connectionDownstream).map(item =>
            <option key={item.id} value={item.id}>{item.workflow_name} · {item.id}</option>)}
        </select>
      </label>
      {schedules.find(item => item.id === connectionUpstream)?.connection_outputs?.length > 0
        ? <label>Named output
          <select value={connectionOutput} disabled={busy || !connectionUpstream} onChange={event => setConnectionOutput(event.target.value)}>
            <option value="">Choose named output</option>
            {(schedules.find(item => item.id === connectionUpstream)?.connection_outputs || []).map(name =>
              <option key={name} value={name}>{name}</option>)}
          </select>
        </label>
        : <p>Output: single CSV</p>}
      <label>Downstream schedule
        <select value={connectionDownstream} disabled={busy} onChange={event => setConnectionDownstream(event.target.value)}>
          <option value="">Choose schedule</option>{schedules.filter(item =>
            item.state === 'active' && item.id !== connectionUpstream && !item.connection_from
            && !item.inputs.some(input => ['folder', 'sqlite'].includes(input.kind))
            && !item.large_csv_inputs).map(item =>
            <option key={item.id} value={item.id}>{item.workflow_name} · {item.id}</option>)}
        </select>
      </label>
      <button disabled={busy || !connectionUpstream || !connectionDownstream
        || (schedules.find(item => item.id === connectionUpstream)?.connection_outputs?.length > 0 && !connectionOutput)}
        onClick={connectSchedules}>Connect workflows</button>
      {!busy && (!connectionUpstream || !connectionDownstream
        || (schedules.find(item => item.id === connectionUpstream)?.connection_outputs?.length > 0 && !connectionOutput))
        && <p className="workflow-guidance">Choose both schedules and, if requested, an upstream named output.</p>}
      {schedules.filter(item => item.connections?.length || item.connection_from).map(item => <div key={item.id}>
        {item.connections?.map(connection => <p key={connection.id}>
          {item.workflow_name} → {schedules.find(target => target.id === connection.downstream_schedule_id)?.workflow_name || connection.downstream_schedule_id}
          {connection.output_name ? ` · output ${connection.output_name}` : ' · single output'}
          <button disabled={busy} onClick={() => disconnectSchedule(item, connection)}>Disconnect</button>
        </p>)}
        {item.connection_from && <p>Receives {item.connection_from.output_name || 'single output'} from {schedules.find(source => source.id === item.connection_from.upstream_schedule_id)?.workflow_name || item.connection_from.upstream_schedule_id}.</p>}
      </div>)}
    </fieldset>}
    {browserMode && <details className="workflow-schedule-group" open>
      <summary>Optional local folder helper</summary>
      <p>Pair the separately installed Windows helper to monitor exact local files or selected folders while Chrome is closed. It uploads stable CSV, TSV, JSON, Parquet and XLSX snapshots to this account’s encrypted vault; the cloud worker runs queued snapshots. The helper can also deliver completed schedules to a folder you explicitly register here.</p>
      {helperStatus?.paired
        ? <p role="status">Paired helper: {helperStatus.device_id}. The helper checks folders every 15 seconds and waits 60 seconds for files to settle.</p>
        : helperStatus?.pairing_code
          ? <p>One-time pairing code: <strong>{helperStatus.pairing_code}</strong>. Pairing is limited to this signed-in account and current FalconBroom website.</p>
          : !helperError && <p role="status">Checking whether the helper is running…</p>}
      {helperStatus?.paired
        ? <div>
          <button type="button" disabled={helperBusy} onClick={addHelperFile}>Choose an exact local file…</button>
          {helperFiles.length > 0
            ? <ul>{helperFiles.map(file => <li key={file.id}>{file.name}{' '}
              <button type="button" disabled={helperBusy} onClick={() => removeHelperFile(file)}>Remove file</button>
            </li>)}</ul>
            : <p>No exact local files registered yet.</p>}
          <button type="button" disabled={helperBusy} onClick={addHelperFolder}>Choose a local folder…</button>
          <button type="button" disabled={helperBusy} onClick={revokeHelper}>Revoke pairing</button>
          {helperFolders.length > 0
            ? <ul>{helperFolders.map(folder => <li key={folder.id}>{folder.name}{' '}
              <button type="button" disabled={helperBusy} onClick={() => removeHelperFolder(folder)}>Remove folder</button>
            </li>)}</ul>
            : <p>No local folders registered yet.</p>}
          <button type="button" disabled={helperBusy} onClick={addHelperSQLiteDatabase}>Choose a SQLite database…</button>
          {helperDatabases.length > 0
            ? <ul>{helperDatabases.map(database => <li key={database.id}>{database.name}{' '}
              <button type="button" disabled={helperBusy} onClick={() => removeHelperSQLiteDatabase(database)}>Remove database</button>
            </li>)}</ul>
            : <p>No SQLite databases registered yet.</p>}
          <button type="button" disabled={helperBusy} onClick={addHelperDeliveryFolder}>Choose a scheduled-output folder…</button>
          {helperDeliveryFolders.length > 0
            ? <ul>{helperDeliveryFolders.map(folder => <li key={folder.id}>{folder.name}{' '}
              <button type="button" disabled={helperBusy} onClick={() => removeHelperDeliveryFolder(folder)}>Remove destination</button>
            </li>)}</ul>
            : <p>No local output destinations registered yet.</p>}
        </div>
        : <button type="button" disabled={helperBusy || !helperStatus?.pairing_code || !helperAccountId} onClick={pairHelper}>Pair this computer</button>}
      {helperStatus?.last_error && <p role="alert">Helper status: {helperStatus.last_error}</p>}
      {helperError && <p role="alert">{helperError}</p>}
      <p>Stable file, SQLite table and folder snapshots are uploaded to the encrypted account vault. Removing a source pauses its schedules but does not delete queued snapshots, outputs or history.</p>
    </details>}
    <p>Retention cleanup is reviewed and confirmed item by item, not automatic. External copies and backups remain.{!webMode && ' Optional Windows notifications use a generic message that Windows may retain after sign-out.'}</p>
    {browserMode && <div>
      <p>Browser notifications are configured per schedule. They are generic and checked only while this signed-in page is open; they do not use Web Push and will not arrive while the browser is closed.</p>
      {browserNotificationError && <p role="alert">{browserNotificationError}</p>}
    </div>}
    {workflow?.status === 'approved' ? <div>
      <p>Configure {workflow.name}, version {workflow.version}. Column mappings use the choices above; other columns must match by name.</p>
      <p>Only joins saved in this approved version are included; unsaved manual joins are not scheduled.</p>
      <fieldset className="workflow-schedule-group">
      <legend>1. Inputs</legend>
      {webMode && <div>
        <label>Upload files to the account vault
        <input type="file" accept=".csv,.tsv,.json,.parquet,.xlsx" multiple disabled={busy}
            onChange={event => { uploadBrowserFiles(event.target.files); event.target.value = '' }} />
        </label>
        <label>Upload a folder’s files
          <input type="file" accept=".csv,.tsv,.json,.parquet,.xlsx" multiple disabled={busy}
            ref={element => { if (element) element.setAttribute('webkitdirectory', '') }}
            onChange={event => { uploadBrowserFiles(event.target.files); event.target.value = '' }} />
        </label>
        <label>Upload a large CSV/TSV
          <input type="file" accept=".csv,.tsv" disabled={busy || !workflow?.id}
            onChange={event => { uploadLargeBrowserFile(event.target.files?.[0]); event.target.value = '' }} />
        </label>
        <p>Vault schedules use uploaded copies. For unattended monitoring of a changing exact local file or folder, pair the optional Windows helper below; its uploaded snapshots are processed in the cloud. Standard uploads are limited to 20 MiB. Large CSV/TSV uploads require the explicit large-input option below and are limited by current API memory and storage; available capacity can change. Folder structure is not retained in manual uploads.</p>
      </div>}
      {Array.from({ length: templates.length + 1 }, (_, index) => {
        const selected = inputs[index] || {}
        const kind = selected.kind || 'vault'
        const path = kind === 'vault' || kind === 'helper_folder' || kind === 'helper_sqlite'
          ? selected.sample_path || selected.path || currentInputs[index]?.path : selected.path
        return <fieldset key={index}>
          <legend>Input {index + 1}{index ? ` (${templates[index - 1].left_key} to ${templates[index - 1].right_key})` : ' (main)'}</legend>
          <label>Input source
            <select value={kind} disabled={busy} onChange={event => updateInput(index, {
              kind: event.target.value,
              path: event.target.value === 'helper_folder' ? currentInputs[index]?.path || '' : '',
              sample_path: event.target.value === 'helper_folder' ? currentInputs[index]?.path || '' : '',
              ...(event.target.value === 'helper_file' ? {
                path: currentInputs[index]?.path || '',
                sample_path: currentInputs[index]?.path || '',
              } : {}),
              helper_device_id: ['helper_file', 'helper_folder'].includes(event.target.value) ? helperStatus?.device_id : undefined,
              helper_file_id: event.target.value === 'helper_file' ? '' : undefined,
              helper_folder_id: '',
              helper_database_id: '',
              sqlite_tables: [],
              table_name: '',
              sheet: event.target.value === 'vault' || event.target.value === 'helper_folder' ? null : '',
            })}>
              <option value="vault">Use the uploaded vault input above</option>
              {browserMode && helperStatus?.paired && helperFolders.length > 0 && <option value="helper_folder">Monitor a folder with the local helper</option>}
              {browserMode && helperStatus?.paired && helperFiles.length > 0 && <option value="helper_file">Monitor an exact local file with the helper</option>}
              {browserMode && helperStatus?.paired && helperDatabases.length > 0 && <option value="helper_sqlite">Monitor a SQLite table with the local helper</option>}
              {!webMode && <option value="local">Use an exact local file</option>}
              {!webMode && <option value="folder">Scan a local folder</option>}
              {!webMode && <option value="sqlite">Read a SQLite table</option>}
            </select>
          </label>
          {webMode && kind === 'vault' && <label>Uploaded account-vault input
            <select value={selected.path || currentInputs[index]?.path || ''} disabled={busy} onChange={event =>
              updateInput(index, { path: event.target.value, sheet: '' })}>
              <option value="">Choose an uploaded file</option>
              {currentInputs[index]?.path && !browserVaultFiles.some(file => file.path === currentInputs[index].path)
                && <option value={currentInputs[index].path}>{currentInputs[index].path.split(/[\\/]/).pop()}</option>}
              {browserVaultFiles.map((file, fileIndex) =>
                <option key={`${file.path}-${fileIndex}`} value={file.path}>{file.name}</option>)}
            </select>
          </label>}
          {browserMode && kind === 'helper_folder' && <div>
            <label>Monitored local folder
              <select value={selected.helper_folder_id || ''} disabled={busy} onChange={event =>
                updateInput(index, {
                  helper_device_id: helperStatus?.device_id,
                  helper_folder_id: event.target.value,
                })}>
                <option value="">Choose a helper folder</option>
                {helperFolders.map(folder => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
              </select>
            </label>
            <label>Sample from the account vault
              <select value={selected.sample_path || currentInputs[index]?.path || ''} disabled={busy} onChange={event =>
                updateInput(index, { sample_path: event.target.value, path: event.target.value, sheet: '' })}>
                <option value="">Choose a sample file</option>
                {currentInputs[index]?.path && <option value={currentInputs[index].path}>{currentInputs[index].path.split(/[\\/]/).pop()}</option>}
                {browserVaultFiles.map((file, fileIndex) => <option key={`${file.path}-${fileIndex}`} value={file.path}>{file.name}</option>)}
              </select>
            </label>
            <p>Each stable file set is uploaded and queued separately. Joined folder inputs match filenames (without extension), ignoring case. Every schedule input must come from a folder on this paired helper.</p>
          </div>}
          {browserMode && kind === 'helper_sqlite' && <div>
            <label>Monitored SQLite database
              <select value={selected.helper_database_id || ''} disabled={busy} onChange={async event => {
                const databaseId = event.target.value
                updateInput(index, {
                  helper_device_id: helperStatus?.device_id,
                  helper_database_id: databaseId,
                  sqlite_tables: [],
                  table_name: '',
                  path: '',
                  sample_path: '',
                })
                if (!databaseId) return
                try {
                  const result = await getLocalSQLiteHelperTables(databaseId)
                  updateInput(index, { sqlite_tables: result.tables || [] })
                } catch (error) {
                  setError(error.message || String(error))
                }
              }}>
                <option value="">Choose a registered database</option>
                {helperDatabases.map(database => <option key={database.id} value={database.id}>{database.name}</option>)}
              </select>
            </label>
            <label>Table
              <select value={selected.table_name || ''} disabled={busy || !selected.helper_database_id}
                onChange={event => updateInput(index, { table_name: event.target.value, path: '', sample_path: '' })}>
                <option value="">Choose a table</option>
                {(selected.sqlite_tables || []).map(table => <option key={table} value={table}>{table}</option>)}
              </select>
            </label>
            <button type="button" disabled={busy || !selected.helper_database_id || !selected.table_name}
              onClick={async () => {
                setBusy(true)
                setError('')
                try {
                  const result = await snapshotLocalSQLiteHelperTable(selected.helper_database_id, selected.table_name)
                  updateInput(index, { path: result.path, sample_path: result.path })
                  setBrowserVaultFiles(current => [...current.filter(file => file.path !== result.path), { path: result.path, name: result.name }])
                } catch (error) {
                  setError(error.message || String(error))
                } finally {
                  setBusy(false)
                }
              }}>Upload table sample to vault</button>
            <p>The helper reads the selected table read-only and uploads a CSV snapshot, not the database file. Changed database snapshots are queued for the next scheduled run; SQLite databases and journals are each limited to 100 MiB, and table snapshots to 20 MiB.</p>
          </div>}
          {kind === 'local' && <button disabled={busy} onClick={() => chooseInput(index)}>Choose local file</button>}
          {kind === 'sqlite' && <div>
            <button disabled={busy} onClick={() => chooseSQLite(index)}>Choose SQLite database</button>
            <label>Table <select value={selected.tableName || ''} disabled={busy} onChange={event => updateInput(index, { tableName: event.target.value })}>
              <option value="">Choose a table</option>{(selected.tables || []).map(table => <option key={table} value={table}>{table}</option>)}
            </select></label>
            <p>Reads the entire selected table in a consistent read-only transaction. Views, virtual tables, generated columns and BLOBs are unsupported; SQLite may use its normal shared-memory file for a live WAL database.</p>
          </div>}
          {kind === 'folder' && <div>
            <button disabled={busy} onClick={() => chooseInputFolder(index)}>Choose input folder</button>
            <p>Upload an example for this input above to validate its columns: {currentInputs[index]?.path || 'no example uploaded'}.</p>
            {selected.folderIdentity && <p>Volume: {selected.folderIdentity.volume}; folder ID: {selected.folderIdentity.file_id}.</p>}
          </div>}
          <p>{path || (kind === 'vault' ? 'Upload this input above first.' : 'No local file selected.')}</p>
          {kind !== 'sqlite' && kind !== 'helper_sqlite' && <label>Worksheet name for XLSX (if needed)
            <input value={selected.sheet ?? currentInputs[index]?.sheet ?? ''} disabled={busy}
              onChange={event => updateInput(index, { sheet: event.target.value })} />
          </label>}
        </fieldset>
      })}
      {!webMode && <p>Folder joins require a main input folder. Matching uses the same filename without extension, ignoring case. Existing files are included; new or changed matched sets run separately. Files modified within 60 seconds wait; this cannot guarantee another application has finished writing. Missing or ambiguous matches pause the schedule. Subfolders are not scanned.</p>}
      </fieldset>
      <fieldset className="workflow-schedule-group">
      <legend>2. Timing</legend>
      <label>Schedule type <select value={scheduleMode} disabled={busy} onChange={event => setScheduleMode(event.target.value)}>
        <option value="interval">Fixed interval</option><option value="calendar">Calendar schedule</option>
      </select></label>
      {scheduleMode === 'interval' ? <>
      <label>First automatic run <input type="datetime-local" value={firstDue} disabled={busy} onChange={event => { setFirstDue(event.target.value); setConfirm(false) }} /></label>
      <label>Repeat <select value={interval} disabled={busy} onChange={event => { setIntervalDays(event.target.value); setConfirm(false) }}>
        <option value="1">Every day</option><option value="7">Every 7 days</option><option value="30">Every 30 days</option>
      </select></label>
      </> : <fieldset>
        <legend>Calendar schedule</legend>
        <label>Start date <input type="date" value={calendarDate} disabled={busy} onChange={event => setCalendarDate(event.target.value)} /></label>
        <label>Local time <input type="time" value={calendarTime} disabled={busy} onChange={event => setCalendarTime(event.target.value)} /></label>
        <label>IANA time zone <input value={calendarZone} disabled={busy} placeholder="America/New_York" onChange={event => setCalendarZone(event.target.value)} /></label>
        <label>Repeat <select value={calendarKind} disabled={busy} onChange={event => setCalendarKind(event.target.value)}>
          <option value="weekly">Selected weekdays</option><option value="monthly">Monthly</option>
        </select></label>
        {calendarKind === 'weekly' ? ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'].map((name, index) =>
          <label key={name}><input type="checkbox" checked={weekdays.includes(index)} disabled={busy} onChange={event =>
            setWeekdays(current => event.target.checked ? [...current, index] : current.filter(day => day !== index))} /> {name}</label>
        ) : <label>Day of month <select value={monthDay} disabled={busy} onChange={event => setMonthDay(event.target.value)}>
          <option value="last">Last day</option>{Array.from({ length: 31 }, (_, index) => <option key={index + 1} value={index + 1}>{index + 1}</option>)}
        </select></label>}
        <p>Nonexistent daylight-saving times are skipped; repeated times run once at their first occurrence. Dates not present in a month are skipped. Missed times are caught up once.</p>
        <button type="button" disabled={busy} onClick={previewCalendar}>Preview upcoming runs</button>
        {calendarPreview?.context === calendarContext && <ul>{calendarPreview.upcoming.map(value =>
          <li key={value}>{value.replace('T', ' ')} ({calendarZone.trim()})</li>
        )}</ul>}
      </fieldset>}
      </fieldset>
      <fieldset className="workflow-schedule-group">
      <legend>3. Optional processing and warnings</legend>
      <label><input type="checkbox" checked={allowExtra} disabled={busy} onChange={event => { setAllowExtra(event.target.checked); setConfirm(false) }} /> Allow additional input columns to appear in the output</label>
      <label><input type="checkbox" checked={largeCsvInputs} disabled={busy} onChange={event => { setLargeCsvInputs(event.target.checked); setConfirm(false) }} /> Allow resource-limited large CSV/TSV schedules</label>
      {largeCsvInputs && <p>One CSV/TSV input only; no joins, branches or quality rules. Only trim, rename, drop column and delete row steps are supported. The API calculates input and output capacity from currently available memory, commit and vault storage; it can change between upload and run. Inputs remain limited to 100,000 rows, 200 columns and one million cells, with a 1 MiB header limit and a time-limited worker. Large inputs are uploaded to and processed by the cloud service; they are encrypted at rest, not end-to-end encrypted. Other formats retain their existing limits.</p>}
      {templates.length > 0 && <label><input type="checkbox" checked={warnUnmatched} disabled={busy} onChange={event => setWarnUnmatched(event.target.checked)} /> Warn when saved joins contain rows with no matching key</label>}
      {!workflow.branch_graph && <div>
        <label>Output key for a change report (optional) <input value={incrementalKey} disabled={busy} onChange={event => setIncrementalKey(event.target.value)} /></label>
        <p>Each successful run keeps its full output and reports added, changed, removed and unchanged rows compared with the previous output for the same input. Keys must be unique and nonempty. Comparisons use cell text values, not workbook formatting or metadata; formula cells in the selected output sheet are unsupported. The encrypted comparison ledger supports up to 200 inputs and 10,000 rows total; removing a file from a folder is not reported as row deletion. A failed report pauses delivery for review.</p>
      </div>}
      {!webMode && <label>Warn when a local input has not changed for this many hours (optional)
        <input type="number" min="1" max="8760" step="1" value={freshnessHours} disabled={busy} onChange={event => setFreshnessHours(event.target.value)} />
      </label>}
      {!webMode && <p>Checks local file modification times and, for each folder, its newest supported file; empty or unavailable folders also alert. Vault inputs are not monitored. Checks happen only while this app is open and signed in; timestamps do not prove data completeness.</p>}
      </fieldset>
      {(browserMode || !webMode) && <>
      <fieldset className="workflow-schedule-group">
      <legend>4. Optional delivery</legend>
      <label><input type="checkbox" checked={delivery} disabled={busy} onChange={event => { setDelivery(event.target.checked); setConfirm(false) }} /> Also save a copy to a local folder</label>
      {delivery && <div>
        {workflow.branch_graph && <fieldset>
          <legend>Named outputs to include in one ZIP bundle</legend>
          <p>Only selected outputs are delivered. The complete run remains in the encrypted vault.</p>
          <p role="alert">An interruption can leave a temporary ZIP in the destination folder, including plaintext if unencrypted delivery is selected.</p>
          {workflow.branch_graph.outputs.map(output => <label key={output.name}>
            <input type="checkbox" checked={deliveryOutputs.includes(output.name)} disabled={busy} onChange={event => {
              setDeliveryOutputs(current => event.target.checked ? [...current, output.name] : current.filter(name => name !== output.name))
              setConfirm(false)
            }} /> {output.name}
          </label>)}
        </fieldset>}
        <label>Delivery format <select value={deliveryFormat} disabled={busy} onChange={event => { setDeliveryFormat(event.target.value); setConfirm(false) }}>
          <option value="plaintext">{workflow.branch_graph ? 'Unencrypted ZIP' : 'Unencrypted copy'}</option><option value="encrypted_zip">AES-256 encrypted ZIP</option>
        </select></label>
        <p>{deliveryFormat === 'plaintext' ? 'Folder copies are plaintext and may be synced by other software.' : 'ZIP filenames and archive entry names are not encrypted; use a strong passphrase and keep it separately.'} Existing files are never overwritten.</p>
        {deliveryFormat === 'encrypted_zip' && <div>
          <label>ZIP passphrase <input type="password" autoComplete="new-password" value={password} disabled={busy} onChange={event => { setPassword(event.target.value); setConfirm(false) }} /></label>
          <label>Confirm ZIP passphrase <input type="password" autoComplete="new-password" value={passwordConfirmation} disabled={busy} onChange={event => { setPasswordConfirmation(event.target.value); setConfirm(false) }} /></label>
          <label><input type="checkbox" checked={rememberPassphrase} disabled={busy} onChange={event => { setRememberPassphrase(event.target.checked); setConfirm(false) }} /> Remember this passphrase for this schedule</label>
          <p>{browserMode
            ? 'The passphrase is stored encrypted at rest in the account workspace so the cloud worker can create scheduled ZIPs. The service can access it while processing; this is not end-to-end encryption.'
            : 'Remembered passphrases are encrypted in your account workspace. Someone controlling your Windows account or malicious software running as you may be able to access them.'}</p>
        </div>}
        {browserMode
          ? <label>Output folder on paired helper
            <select value={helperDeliveryFolderId} disabled={busy || !helperStatus?.paired} onChange={event => {
              setHelperDeliveryFolderId(event.target.value)
              setConfirm(false)
            }}>
              <option value="">Choose a registered output folder</option>
              {helperDeliveryFolders.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          : <div><button disabled={busy} onClick={async () => {
          setBusy(true)
          try {
            const chosen = await window.__TAURI_INTERNALS__.invoke('choose_workflow_folder')
            if (chosen) {
              setFolder('')
              setFolderIdentity(null)
              setConfirm(false)
              const { identity } = await jsonRequest(request, `${endpoint}/inspect-folder`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ output_folder: chosen }),
              })
              setFolder(chosen)
              setFolderIdentity(identity)
            }
          } catch (err) { setError(String(err)) } finally { setBusy(false) }
        }}>Choose delivery folder</button> {folder}
        {folderIdentity && <p>Volume: {folderIdentity.volume}; folder ID: {folderIdentity.file_id}. Verify these details before authorizing.</p>}</div>}
      </div>}
      </fieldset>
      </>}
      <label><input type="checkbox" checked={confirmed} disabled={busy} onChange={event => setConfirm(event.target.checked ? confirmationContext : false)} /> I authorize automatic runs with these inputs, mappings and delivery settings.</label>
      <button disabled={busy || !confirmed} aria-describedby={busy || !confirmed ? 'workflow-schedule-save-help' : undefined} onClick={save}>Save automatic schedule</button>
      {(busy || !confirmed) && <p className="workflow-guidance" id="workflow-schedule-save-help">{busy ? 'An action is in progress.' : 'Review the settings and confirm authorization before saving.'}</p>}
    </div> : <p>Select an approved workflow version above to create a schedule.</p>}
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {schedulesLoaded && !schedules.length && <p>No automatic schedules.</p>}
    {schedules.map(schedule => {
      const needsReview = schedule.state === 'paused' || schedule.folder_pending || schedule.connection_inflight
        || schedule.connection_backlog?.outbox_pending || schedule.connection_pending?.length
        || schedule.connection_dead_letters?.length || schedule.last_result?.quality_warnings
        || schedule.last_relationship_warning || schedule.freshness_alert
        || ['failed', 'blocked', 'interrupted', 'delivery_failed', 'change_report_failed', 'passphrase_required', 'folder_reauthorization_required', 'relationship_warning', 'schema_review_required', 'connection_queue_full'].includes(schedule.last_result?.status)
      const historyLink = workflowHistoryTarget(history, schedule.folder_pending?.run_id
        || schedule.connection_inflight?.downstream_run_id || schedule.last_result?.run_id || schedule.last_relationship_warning?.run_id)
      return <div className="history-item" id={`automatic-schedule-${schedule.id}`} key={schedule.id}>
      <div>
        <strong>{schedule.workflow_name}</strong> · version {schedule.workflow_version} · {schedule.state}
        <div>Schedule ID: {schedule.id}</div>
        <div>Next run: {new Date(schedule.next_due).toLocaleString()} · {schedule.calendar ? `calendar schedule (${schedule.calendar.timezone})` : `every ${schedule.interval_days} days`}</div>
        {schedule.calendar && <div>
          {schedule.calendar.kind === 'weekly'
            ? `Weekdays: ${schedule.calendar.weekdays.map(day => ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'][day]).join(', ')}`
            : `Monthly: ${schedule.calendar.day === 'last' ? 'last day' : `day ${schedule.calendar.day}`}`}
          {' '}at {schedule.calendar.time} ({schedule.calendar.timezone})
        </div>}
        {schedule.last_skipped && <div>Last skipped: {new Date(schedule.last_skipped).toLocaleString()}</div>}
        {schedule.inputs.map((input, index) => {
          const helperSource = schedule.local_helper?.sources?.find(source => source.input_index === index)
          return <div key={index}>Input {index + 1}: {helperSource
            ? helperSource.kind === 'sqlite'
              ? `monitored SQLite table ${helperSource.database_name}.${helperSource.table_name}`
              : helperSource.kind === 'file'
                ? `monitored local file ${helperSource.name}`
                : `monitored folder ${helperSource.name}`
            : input.kind === 'local' ? 'local file' : input.kind === 'folder' ? 'local folder' : input.kind === 'sqlite' ? 'SQLite database' : 'vault input'}
            {!helperSource && ` ${input.path}`}{input.sheet_name ? `, sheet ${input.sheet_name}` : ''}{input.table_name ? `, table ${input.table_name}` : ''}
          </div>
        })}
        {schedule.local_helper && (schedule.local_helper.sources?.length > 0 || schedule.local_helper.delivery_folder) && <div>
          {schedule.local_helper.sources?.length > 0 && <>
            <strong>Monitored local-folder queue:</strong> {schedule.local_folder_queue_count || 0} input set(s) waiting for the cloud worker.
            {schedule.local_folder_queue?.length > 0 && <ul>{schedule.local_folder_queue.map(item => <li key={item.id}>
              {item.input_names.join(', ')} · detected {new Date(item.created_at).toLocaleString()} · {item.attempts} attempt(s)
              <button disabled={busy || schedule.state === 'running'} onClick={() => skipLocalFolderInput(schedule, item)}>Skip queued input</button>
            </li>)}</ul>}
          </>}
          {schedule.local_helper.delivery_folder && <div>
            Scheduled output folder: {schedule.local_helper.delivery_folder.name} · {schedule.local_delivery_queue_count || 0} output(s) waiting for this helper.
          </div>}
        </div>}
        {schedule.folder_pending && <div role="alert">Input requiring review: {schedule.folder_pending.name}{schedule.folder_pending.run_id ? `; run ID ${schedule.folder_pending.run_id}` : '; no run ID was recorded'}. Check run history and any delivery before choosing how to reconcile.</div>}
        {schedule.connection_backlog?.outbox_pending > 0 && <div role="alert">Upstream connection outbox: {schedule.connection_backlog.outbox_pending} item(s) still need dispatch; the scheduler will retry.
          {schedule.connection_outbox_errors?.map(item => <div key={item.connection_id}>{item.downstream_schedule_id}: {item.message}</div>)}
        </div>}
        {schedule.connection_pending?.length > 0 && <div role="status">Connected backlog: {schedule.connection_pending.length} run(s) waiting.
          <ul>{schedule.connection_pending.map(item => <li key={item.id}>
            {item.upstream_schedule_id} / {item.upstream_run_id}{item.output_name ? ` (${item.output_name})` : ''} · {item.attempts || 0} attempt(s)
            {item.last_error ? ` · ${item.last_error}` : ''}
            <button disabled={busy || schedule.state === 'running'} onClick={() => connectionQueueAction(
              schedule, `queue/${encodeURIComponent(item.id)}/skip`,
              `Move connected input ${item.upstream_run_id} to the dead-letter archive? Review its run history and any output first; an interrupted run may have partial artifacts.`,
            )}>Skip to dead-letter archive</button>
          </li>)}</ul>
        </div>}
        {schedule.connection_dead_letters?.length > 0 && <div role="alert"><strong>Dead-letter archive ({schedule.connection_dead_letters.length})</strong>
          <ul>{schedule.connection_dead_letters.map(item => <li key={item.id}>
            {item.upstream_schedule_id} / {item.upstream_run_id}{item.output_name ? ` (${item.output_name})` : ''} · {item.attempts || 0} attempt(s)
            {item.last_error ? ` · ${item.last_error}` : ''}
            <button disabled={busy || schedule.state === 'running'} onClick={() => connectionQueueAction(
              schedule, `dead-letters/${encodeURIComponent(item.id)}/retry`,
              `Replay connected input ${item.upstream_run_id} at the head of the queue? It will be processed again.`,
            )}>Replay</button>
            <button disabled={busy} onClick={() => connectionQueueAction(
              schedule, `dead-letters/${encodeURIComponent(item.id)}/delete`,
              `Permanently remove ${item.upstream_run_id} from the dead-letter archive?`,
            )}>Delete archived item</button>
          </li>)}</ul>
        </div>}
        {schedule.connection_inflight && <div role="alert">Connected run {schedule.connection_inflight.downstream_run_id || 'before run creation'} needs review before retrying.</div>}
        {schedule.last_connection && <div>Latest lineage: upstream schedule {schedule.last_connection.upstream_schedule_id}, run {schedule.last_connection.upstream_run_id}, output {schedule.last_connection.output_name || 'single output'}.</div>}
        {schedule.last_result?.status === 'schema_review_required' && <div id={`schema-review-${schedule.id}`}><SchemaApproval schedule={schedule} request={request} jsonRequest={jsonRequest} onSchedulesChanged={onSchedulesChanged} /></div>}
        {schedule.freshness_hours && <div>Freshness threshold: {schedule.freshness_hours} hours (local inputs only).</div>}
        {schedule.large_csv_inputs && <div>Large CSV/TSV mode: input and output are limited by current API memory and storage, plus row, column, cell and worker-time safeguards.</div>}
        {schedule.incremental_key && <div>Change report key: {schedule.incremental_key}</div>}
        {schedule.freshness_alert && <div role="alert">Input freshness warning: {schedule.freshness_alert.issues.map(issue => `input ${issue.input}: ${issue.status.replaceAll('_', ' ')}`).join('; ')}.</div>}
        <ReconciliationReview schedule={schedule} request={request} jsonRequest={jsonRequest} onSchedulesChanged={onSchedulesChanged} />
        <div>{browserMode ? 'Browser' : 'Windows'} notifications: {schedule.windows_notifications ? 'on' : 'off'}.
          <button disabled={busy} onClick={() => change(schedule, schedule.windows_notifications ? 'disable-notifications' : 'enable-notifications')}>
            {schedule.windows_notifications
              ? `Turn off ${browserMode ? 'browser' : 'Windows'} notifications`
              : `Turn on ${browserMode ? 'browser' : 'Windows'} notifications`}
          </button>
        </div>
        {schedule.last_relationship_warning && <div role="alert">Latest relationship warning: {schedule.last_relationship_warning.unmatched_rows} unmatched join-stage row(s), run {schedule.last_relationship_warning.run_id}. Review history.</div>}
        <details><summary>Saved input columns and mappings</summary>
          {schedule.input_columns.map((columns, index) => <div key={index}>Input {index + 1}: {columns.join(', ')}</div>)}
          <div>Mappings: {Object.entries(schedule.column_mapping).map(([name, value]) => `${name} → ${value}`).join(', ') || 'by name'}</div>
          {schedule.extra_columns?.map((columns, index) => columns.length > 0 && <div key={index}>Additional input {index + 1} columns: {columns.join(', ')}</div>)}
        </details>
        <div>Delivery: {schedule.local_helper?.delivery_folder
          ? `${schedule.delivery_format === 'encrypted_zip' ? 'encrypted ZIP' : 'unencrypted copy'} to helper folder ${schedule.local_helper.delivery_folder.name}`
          : schedule.output_folder
            ? `${schedule.delivery_format === 'encrypted_zip' ? 'encrypted ZIP' : 'unencrypted copy'} to ${schedule.output_folder}`
            : 'encrypted vault only'}</div>
        {schedule.delivery_outputs?.length > 0 && <div>ZIP outputs: {schedule.delivery_outputs.join(', ')}</div>}
        {schedule.delivery_format === 'encrypted_zip' && <div>
          <p>{schedule.passphrase_remembered
            ? browserMode ? 'A passphrase is saved encrypted at rest in the account workspace.' : 'A passphrase is saved encrypted on this device.'
            : 'No passphrase is saved for this schedule.'} {schedulePassphrases[schedule.id] ? 'A session passphrase is also set and takes precedence.' : 'No session passphrase is set.'} The schedule pauses before running if neither is available. A different passphrase changes future ZIPs, not existing ones.</p>
          <label>ZIP passphrase <input type="password" autoComplete="new-password" disabled={busy} value={sessionPasswords[schedule.id]?.password || ''} onChange={event => setSessionPasswords(current => ({ ...current, [schedule.id]: { ...current[schedule.id], password: event.target.value } }))} /></label>
          <label>Confirm ZIP passphrase <input type="password" autoComplete="new-password" disabled={busy} value={sessionPasswords[schedule.id]?.confirmation || ''} onChange={event => setSessionPasswords(current => ({ ...current, [schedule.id]: { ...current[schedule.id], confirmation: event.target.value } }))} /></label>
          <button disabled={busy} onClick={() => {
            try {
              const entry = sessionPasswords[schedule.id] || {}
              validatePassphrase(entry.password || '', entry.confirmation || '')
              setSchedulePassphrase(schedule.id, entry.password)
              setSessionPasswords(current => ({ ...current, [schedule.id]: {} }))
              setError('')
              setMessage('Passphrase set for this app session. Resume the schedule if it is paused.')
              onSchedulesChanged()
            } catch (err) { setError(err.message) }
          }}>Set session passphrase</button>
          <button disabled={busy} onClick={() => rememberExisting(schedule)}>Remember on this device</button>
          {schedule.passphrase_remembered && <button disabled={busy} onClick={() => forgetRemembered(schedule)}>Forget saved passphrase</button>}
          {schedulePassphrases[schedule.id] && <button disabled={busy} onClick={() => {
            setSchedulePassphrase(schedule.id, '')
            setMessage('Session passphrase forgotten.')
            onSchedulesChanged()
          }}>Forget session passphrase</button>}
        </div>}
        {schedule.last_result && <div role={['failed', 'blocked', 'interrupted', 'delivery_failed', 'change_report_failed', 'passphrase_required', 'folder_reauthorization_required', 'relationship_warning', 'schema_review_required', 'connection_queue_full'].includes(schedule.last_result.status) ? 'alert' : 'status'}>
          Last result: {schedule.last_result.status}{schedule.last_result.message ? ` — ${schedule.last_result.message}` : ''}{schedule.last_result.input_name ? `; input ${schedule.last_result.input_name}` : ''}{schedule.last_result.run_id ? ` (${schedule.last_result.run_id})` : ''}{schedule.last_result.delivery_path ? `; saved to ${schedule.last_result.delivery_path}` : ''}
        </div>}
        {schedule.last_result?.quality_warnings > 0 && <div role="alert">{schedule.last_result.quality_warnings} quality warning(s); inspect the run history for details.</div>}
        {needsReview && <p><a href={historyLink.href}>{historyLink.label}</a>
          {schedule.last_result?.status === 'schema_review_required' && <> · <a href={`#schema-review-${schedule.id}`}>Go to schema review</a></>}
        </p>}
        {schedule.last_result?.change_report && <div>
          Latest change report for {schedule.last_result.change_report.input}: {schedule.last_result.change_report.counts.added_rows} added, {schedule.last_result.change_report.counts.changed_rows} changed, {schedule.last_result.change_report.counts.removed_rows} removed, {schedule.last_result.change_report.counts.unchanged_rows} unchanged.
        </div>}
        <RetentionReview schedule={schedule} request={request} jsonRequest={jsonRequest} onRetentionChanged={onRetentionChanged} />
      </div>
      <div className="history-actions">
        {schedule.state === 'active' && <button disabled={busy} onClick={() => change(schedule, 'pause')}>Pause</button>}
        {schedule.state === 'paused' && !schedule.folder_pending && <button disabled={busy} onClick={() => change(schedule, 'resume')}>Resume</button>}
        {schedule.state === 'paused' && schedule.folder_pending && <>
          {!schedule.incremental_key && <button disabled={busy} onClick={() => change(schedule, 'mark-processed')}>Mark input processed</button>}
          {schedule.incremental_key && <span>Review history, then retry to keep the change-report baseline consistent.</span>}
          <button disabled={busy} onClick={() => change(schedule, 'retry-input')}>Retry input after review</button>
        </>}
        {schedule.state === 'paused' && schedule.connection_inflight && schedule.last_result?.status === 'failed' && <button disabled={busy} onClick={() => change(schedule, 'retry-connection')}>Review history and retry connected input</button>}
        {schedule.state === 'paused' && schedule.output_folder && <button disabled={busy} onClick={() => reauthorizeFolder(schedule)}>Choose and authorize delivery folder</button>}
        {schedule.state === 'paused' && <button disabled={busy} onClick={() => change(schedule, 'skip')}>Skip due occurrence</button>}
        <button disabled={busy || schedule.state === 'running' || schedule.connection_dead_letters?.length > 0} onClick={() => change(schedule, 'remove')}>Remove automatic schedule</button>
        {!busy && (schedule.state === 'running' || schedule.connection_dead_letters?.length > 0) && <p className="workflow-guidance">
          {schedule.state === 'running' ? 'Wait for the current run to finish before removing this schedule.' : 'Resolve the archived connected inputs before removing this schedule.'}
        </p>}
      </div>
    </div>})}
  </section>
  </>
}
