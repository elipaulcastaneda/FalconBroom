import React, { useEffect, useState } from 'react'
import { BACKEND } from '../config'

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

export default function AutomaticWorkflowSchedules({ workflow, currentInputs, mapping, request, jsonRequest, revision, onSchedulesChanged, onRetentionChanged, setSchedulePassphrase, schedulePassphrases }) {
  const [schedules, setSchedules] = useState([])
  const [inputs, setInputs] = useState([])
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
  const [deliveryFormat, setDeliveryFormat] = useState('plaintext')
  const [deliveryOutputs, setDeliveryOutputs] = useState([])
  const [password, setPassword] = useState('')
  const [passwordConfirmation, setPasswordConfirmation] = useState('')
  const [rememberPassphrase, setRememberPassphrase] = useState(false)
  const [sessionPasswords, setSessionPasswords] = useState({})
  const [allowExtra, setAllowExtra] = useState(false)
  const [warnUnmatched, setWarnUnmatched] = useState(false)
  const [freshnessHours, setFreshnessHours] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const endpoint = `${BACKEND}/desktop/reusable-workflows/automatic-schedules`
  const templates = workflow?.join_template ? [workflow.join_template, ...(workflow.additional_join_templates || [])] : []
  const calendar = { timezone: calendarZone.trim(), start_date: calendarDate, time: calendarTime, kind: calendarKind,
    ...(calendarKind === 'weekly' ? { weekdays } : { day: monthDay === 'last' ? 'last' : Number(monthDay) }) }
  const calendarContext = JSON.stringify(calendar)
  const confirmationContext = JSON.stringify([workflow?.id, currentInputs, mapping, inputs, firstDue, interval, scheduleMode, calendarContext, delivery, folder, folderIdentity, deliveryFormat, deliveryOutputs, rememberPassphrase, allowExtra, warnUnmatched, freshnessHours])
  const confirmed = confirm === confirmationContext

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
    jsonRequest(request, endpoint).then(result => {
      if (active) setSchedules(result.schedules)
    }).catch(err => { if (active) setError(err.message) })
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
        const path = kind === 'vault' ? currentInputs[index]?.path : selected.path
        if (!path) throw new Error(`Choose input ${index + 1}.`)
        if (kind === 'folder' && (!selected.folderIdentity || !currentInputs[index]?.path)) {
          throw new Error(`Choose a folder and upload a sample for input ${index + 1}.`)
        }
        return { kind, path, sheet_name: (selected.sheet ?? currentInputs[index]?.sheet ?? '').trim() || null,
          ...(kind === 'folder' ? { folder_identity: selected.folderIdentity, sample_path: currentInputs[index].path } : {}) }
      })
      if (delivery && (!folder || !folderIdentity)) throw new Error('Choose and verify a local delivery folder.')
      if (delivery && workflow.branch_graph && !deliveryOutputs.length) throw new Error('Choose at least one named output for delivery.')
      if (delivery && deliveryFormat === 'encrypted_zip') validatePassphrase(password, passwordConfirmation)
      const remember = delivery && deliveryFormat === 'encrypted_zip' && rememberPassphrase
      if (remember) requireLocalBackend()
      const columnMapping = Object.fromEntries(Object.entries(mapping).filter(([, value]) => value))
      if (freshnessHours && (!Number.isInteger(Number(freshnessHours)) || Number(freshnessHours) < 1 || Number(freshnessHours) > 8760)) {
        throw new Error('Freshness must be a whole number between 1 and 8760 hours.')
      }
      const result = await jsonRequest(request, endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_id: workflow.id, inputs: selectedInputs, column_mapping: columnMapping,
          first_due: due.toISOString(), interval_days: Number(interval), ...(scheduleMode === 'calendar' ? { calendar } : {}), output_folder: delivery ? folder : null,
          output_folder_identity: delivery ? folderIdentity : null,
          delivery_format: delivery ? deliveryFormat : 'plaintext', delivery_outputs: delivery ? deliveryOutputs : [], allow_extra_columns: allowExtra, warn_unmatched_joins: warnUnmatched && templates.length > 0,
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
    if (action === 'remove' && !window.confirm('Remove this automatic schedule? Run history, outputs and input snapshots remain. Its retention review will no longer be available.')) return
    if (action === 'skip' && !window.confirm('Skip the due occurrence? The schedule will remain paused until you resume it.')) return
    if (action === 'mark-processed' && !window.confirm('Mark this input set as processed without running it again? Check history and delivery first; an unfinished run will not be retried.')) return
    if (action === 'retry-input' && !window.confirm('Retry this input set? If the interrupted run completed, this can produce duplicate outputs or deliveries. Check history first.')) return
    if (action === 'enable-notifications' && !window.confirm('Allow generic Windows notifications for this schedule? Windows may retain notifications after sign-out. They will not contain workflow names, filenames or row data.')) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/${action}`, {
        method: 'POST', ...(['mark-processed', 'retry-input', 'enable-notifications'].includes(action)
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

  return <section className="card" id="workflow-automatic">
    <h2>Automatic workflow schedules</h2>
    <p>Optional: an approved version runs only while this desktop app is open, you are signed in and online account verification succeeds. Missed times run once when available. A run already started may finish after sign-out. The saved version and selected column mappings do not change automatically.</p>
    <p>Exact files are read at their selected paths. Folder inputs are scanned only at scheduled checks; originals are never changed. Successfully read local inputs are retained as encrypted snapshots; completed outputs are also stored in the account vault. Schema changes, blocking quality rules, errors or interruptions pause the schedule; inspect history before resuming. Warnings do not block runs.</p>
    {workflow?.status === 'approved' ? <div>
      <p>Configure {workflow.name}, version {workflow.version}. Column mappings use the choices above; other columns must match by name.</p>
      <p>Only joins saved in this approved version are included; unsaved manual joins are not scheduled.</p>
      {Array.from({ length: templates.length + 1 }, (_, index) => {
        const selected = inputs[index] || {}
        const kind = selected.kind || 'vault'
        const path = kind === 'vault' ? currentInputs[index]?.path : selected.path
        return <fieldset key={index}>
          <legend>Input {index + 1}{index ? ` (${templates[index - 1].left_key} to ${templates[index - 1].right_key})` : ' (main)'}</legend>
          <label>Input source
            <select value={kind} disabled={busy} onChange={event => updateInput(index, { kind: event.target.value, path: '', sheet: event.target.value === 'vault' ? null : '' })}>
              <option value="vault">Use the uploaded vault input above</option>
              <option value="local">Use an exact local file</option>
              <option value="folder">Scan a local folder</option>
            </select>
          </label>
          {kind === 'local' && <button disabled={busy} onClick={() => chooseInput(index)}>Choose local file</button>}
          {kind === 'folder' && <div>
            <button disabled={busy} onClick={() => chooseInputFolder(index)}>Choose input folder</button>
            <p>Upload an example for this input above to validate its columns: {currentInputs[index]?.path || 'no example uploaded'}.</p>
            {selected.folderIdentity && <p>Volume: {selected.folderIdentity.volume}; folder ID: {selected.folderIdentity.file_id}.</p>}
          </div>}
          <p>{path || (kind === 'vault' ? 'Upload this input above first.' : 'No local file selected.')}</p>
          <label>Worksheet name for XLSX (if needed)
            <input value={selected.sheet ?? currentInputs[index]?.sheet ?? ''} disabled={busy}
              onChange={event => updateInput(index, { sheet: event.target.value })} />
          </label>
        </fieldset>
      })}
      <p>Folder joins require a main input folder. Matching uses the same filename without extension, ignoring case. Existing files are included; new or changed matched sets run separately. Files modified within 60 seconds wait; this cannot guarantee another application has finished writing. Missing or ambiguous matches pause the schedule. Subfolders are not scanned.</p>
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
      <label><input type="checkbox" checked={allowExtra} disabled={busy} onChange={event => { setAllowExtra(event.target.checked); setConfirm(false) }} /> Allow additional input columns to appear in the output</label>
      {templates.length > 0 && <label><input type="checkbox" checked={warnUnmatched} disabled={busy} onChange={event => setWarnUnmatched(event.target.checked)} /> Warn when saved joins contain rows with no matching key</label>}
      <label>Warn when a local input has not changed for this many hours (optional)
        <input type="number" min="1" max="8760" step="1" value={freshnessHours} disabled={busy} onChange={event => setFreshnessHours(event.target.value)} />
      </label>
      <p>Checks local file modification times and, for each folder, its newest supported file; empty or unavailable folders also alert. Vault inputs are not monitored. Checks happen only while this app is open and signed in; timestamps do not prove data completeness.</p>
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
        <p>{deliveryFormat === 'plaintext' ? 'Folder copies are plaintext and may be synced by other software.' : 'Without device storage, enter the ZIP passphrase again after sign-out or restart. ZIP filenames and archive entry names are not encrypted; use a strong passphrase and keep it separately.'} Existing files are never overwritten.</p>
        {deliveryFormat === 'encrypted_zip' && <div>
          <label>ZIP passphrase <input type="password" autoComplete="new-password" value={password} disabled={busy} onChange={event => { setPassword(event.target.value); setConfirm(false) }} /></label>
          <label>Confirm ZIP passphrase <input type="password" autoComplete="new-password" value={passwordConfirmation} disabled={busy} onChange={event => { setPasswordConfirmation(event.target.value); setConfirm(false) }} /></label>
          <label><input type="checkbox" checked={rememberPassphrase} disabled={busy} onChange={event => { setRememberPassphrase(event.target.checked); setConfirm(false) }} /> Remember this passphrase on this device for this schedule</label>
          <p>Remembered passphrases are encrypted in your account workspace. Someone controlling your Windows account or malicious software running as you may be able to access them.</p>
        </div>}
        <button disabled={busy} onClick={async () => {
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
        {folderIdentity && <p>Volume: {folderIdentity.volume}; folder ID: {folderIdentity.file_id}. Verify these details before authorizing.</p>}
      </div>}
      <label><input type="checkbox" checked={confirmed} disabled={busy} onChange={event => setConfirm(event.target.checked ? confirmationContext : false)} /> I authorize automatic runs with these inputs, mappings and delivery settings.</label>
      <button disabled={busy || !confirmed} onClick={save}>Save automatic schedule</button>
    </div> : <p>Select an approved workflow version above to create a schedule.</p>}
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {!schedules.length && <p>No automatic schedules.</p>}
    {schedules.map(schedule => <div className="history-item" key={schedule.id}>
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
        {schedule.inputs.map((input, index) => <div key={index}>Input {index + 1}: {input.kind === 'local' ? 'local file' : input.kind === 'folder' ? 'local folder' : 'vault input'} {input.path}{input.sheet_name ? `, sheet ${input.sheet_name}` : ''}</div>)}
        {schedule.folder_pending && <div role="alert">Input requiring review: {schedule.folder_pending.name}{schedule.folder_pending.run_id ? `; run ID ${schedule.folder_pending.run_id}` : '; no run ID was recorded'}. Check run history and any delivery before choosing how to reconcile.</div>}
        {schedule.freshness_hours && <div>Freshness threshold: {schedule.freshness_hours} hours (local inputs only).</div>}
        {schedule.freshness_alert && <div role="alert">Input freshness warning: {schedule.freshness_alert.issues.map(issue => `input ${issue.input}: ${issue.status.replaceAll('_', ' ')}`).join('; ')}.</div>}
        <div>Windows notifications: {schedule.windows_notifications ? 'on' : 'off'}.
          <button disabled={busy} onClick={() => change(schedule, schedule.windows_notifications ? 'disable-notifications' : 'enable-notifications')}>
            {schedule.windows_notifications ? 'Turn off Windows notifications' : 'Turn on Windows notifications'}
          </button>
        </div>
        {schedule.last_relationship_warning && <div role="alert">Latest relationship warning: {schedule.last_relationship_warning.unmatched_rows} unmatched join-stage row(s), run {schedule.last_relationship_warning.run_id}. Review history.</div>}
        <details><summary>Saved input columns and mappings</summary>
          {schedule.input_columns.map((columns, index) => <div key={index}>Input {index + 1}: {columns.join(', ')}</div>)}
          <div>Mappings: {Object.entries(schedule.column_mapping).map(([name, value]) => `${name} → ${value}`).join(', ') || 'by name'}</div>
          {schedule.extra_columns?.map((columns, index) => columns.length > 0 && <div key={index}>Additional input {index + 1} columns: {columns.join(', ')}</div>)}
        </details>
        <div>Delivery: {schedule.output_folder ? `${schedule.delivery_format === 'encrypted_zip' ? 'encrypted ZIP' : 'unencrypted copy'} to ${schedule.output_folder}` : 'encrypted vault only'}</div>
        {schedule.delivery_outputs?.length > 0 && <div>ZIP outputs: {schedule.delivery_outputs.join(', ')}</div>}
        {schedule.delivery_format === 'encrypted_zip' && <div>
          <p>{schedule.passphrase_remembered ? 'A passphrase is saved encrypted on this device.' : 'No passphrase is saved on this device.'} {schedulePassphrases[schedule.id] ? 'A session passphrase is also set and takes precedence.' : 'No session passphrase is set.'} The schedule pauses before running if neither is available. A different passphrase changes future ZIPs, not existing ones.</p>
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
        {schedule.last_result && <div role={['failed', 'blocked', 'interrupted', 'delivery_failed', 'passphrase_required', 'folder_reauthorization_required', 'relationship_warning'].includes(schedule.last_result.status) ? 'alert' : 'status'}>
          Last result: {schedule.last_result.status}{schedule.last_result.message ? ` — ${schedule.last_result.message}` : ''}{schedule.last_result.input_name ? `; input ${schedule.last_result.input_name}` : ''}{schedule.last_result.run_id ? ` (${schedule.last_result.run_id})` : ''}{schedule.last_result.delivery_path ? `; saved to ${schedule.last_result.delivery_path}` : ''}
        </div>}
        <RetentionReview schedule={schedule} request={request} jsonRequest={jsonRequest} onRetentionChanged={onRetentionChanged} />
      </div>
      <div className="history-actions">
        {schedule.state === 'active' && <button disabled={busy} onClick={() => change(schedule, 'pause')}>Pause</button>}
        {schedule.state === 'paused' && !schedule.folder_pending && <button disabled={busy} onClick={() => change(schedule, 'resume')}>Resume</button>}
        {schedule.state === 'paused' && schedule.folder_pending && <>
          <button disabled={busy} onClick={() => change(schedule, 'mark-processed')}>Mark input processed</button>
          <button disabled={busy} onClick={() => change(schedule, 'retry-input')}>Retry input after review</button>
        </>}
        {schedule.state === 'paused' && schedule.output_folder && <button disabled={busy} onClick={() => reauthorizeFolder(schedule)}>Choose and authorize delivery folder</button>}
        {schedule.state === 'paused' && <button disabled={busy} onClick={() => change(schedule, 'skip')}>Skip due occurrence</button>}
        <button disabled={busy || schedule.state === 'running'} onClick={() => change(schedule, 'remove')}>Remove automatic schedule</button>
      </div>
    </div>)}
  </section>
}
