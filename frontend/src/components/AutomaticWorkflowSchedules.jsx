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

export default function AutomaticWorkflowSchedules({ workflow, currentInputs, mapping, request, jsonRequest, revision, onSchedulesChanged, setSchedulePassphrase, schedulePassphrases }) {
  const [schedules, setSchedules] = useState([])
  const [inputs, setInputs] = useState([])
  const [firstDue, setFirstDue] = useState('')
  const [interval, setIntervalDays] = useState('7')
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
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const endpoint = `${BACKEND}/desktop/reusable-workflows/automatic-schedules`
  const templates = workflow?.join_template ? [workflow.join_template, ...(workflow.additional_join_templates || [])] : []
  const confirmationContext = JSON.stringify([workflow?.id, currentInputs, mapping, inputs, firstDue, interval, delivery, folder, folderIdentity, deliveryFormat, deliveryOutputs, rememberPassphrase, allowExtra])
  const confirmed = confirm === confirmationContext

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

  async function save() {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const due = new Date(firstDue)
      if (!firstDue || Number.isNaN(due.getTime())) throw new Error('Choose a valid first run time.')
      const selectedInputs = Array.from({ length: templates.length + 1 }, (_, index) => {
        const selected = inputs[index] || {}
        const kind = selected.kind || 'vault'
        const path = kind === 'vault' ? currentInputs[index]?.path : selected.path
        if (!path) throw new Error(`Choose input ${index + 1}.`)
        return { kind, path, sheet_name: (selected.sheet ?? currentInputs[index]?.sheet ?? '').trim() || null }
      })
      if (delivery && (!folder || !folderIdentity)) throw new Error('Choose and verify a local delivery folder.')
      if (delivery && workflow.branch_graph && !deliveryOutputs.length) throw new Error('Choose at least one named output for delivery.')
      if (delivery && deliveryFormat === 'encrypted_zip') validatePassphrase(password, passwordConfirmation)
      const remember = delivery && deliveryFormat === 'encrypted_zip' && rememberPassphrase
      if (remember) requireLocalBackend()
      const columnMapping = Object.fromEntries(Object.entries(mapping).filter(([, value]) => value))
      const result = await jsonRequest(request, endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_id: workflow.id, inputs: selectedInputs, column_mapping: columnMapping,
          first_due: due.toISOString(), interval_days: Number(interval), output_folder: delivery ? folder : null,
          output_folder_identity: delivery ? folderIdentity : null,
          delivery_format: delivery ? deliveryFormat : 'plaintext', delivery_outputs: delivery ? deliveryOutputs : [], allow_extra_columns: allowExtra, confirm: confirmed,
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
    if (action === 'remove' && !window.confirm('Remove this automatic schedule? Existing run history and outputs remain.')) return
    if (action === 'skip' && !window.confirm('Skip the due occurrence? The schedule will remain paused until you resume it.')) return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await jsonRequest(request, `${endpoint}/${encodeURIComponent(schedule.id)}/${action}`, { method: 'POST' })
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
    <p>Each selected local file is read by its exact path, not by scanning a folder. Successfully read local inputs are retained as encrypted snapshots; completed outputs are also stored in the account vault. Schema changes, blocking quality rules, errors or interruptions pause the schedule; inspect history before resuming. Warnings do not block runs.</p>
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
            </select>
          </label>
          {kind === 'local' && <button disabled={busy} onClick={() => chooseInput(index)}>Choose local file</button>}
          <p>{path || (kind === 'vault' ? 'Upload this input above first.' : 'No local file selected.')}</p>
          <label>Worksheet name for XLSX (if needed)
            <input value={selected.sheet ?? currentInputs[index]?.sheet ?? ''} disabled={busy}
              onChange={event => updateInput(index, { sheet: event.target.value })} />
          </label>
        </fieldset>
      })}
      <label>First automatic run <input type="datetime-local" value={firstDue} disabled={busy} onChange={event => { setFirstDue(event.target.value); setConfirm(false) }} /></label>
      <label>Repeat <select value={interval} disabled={busy} onChange={event => { setIntervalDays(event.target.value); setConfirm(false) }}>
        <option value="1">Every day</option><option value="7">Every 7 days</option><option value="30">Every 30 days</option>
      </select></label>
      <label><input type="checkbox" checked={allowExtra} disabled={busy} onChange={event => { setAllowExtra(event.target.checked); setConfirm(false) }} /> Allow additional input columns to appear in the output</label>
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
        <div>Next run: {new Date(schedule.next_due).toLocaleString()} · every {schedule.interval_days} days</div>
        {schedule.last_skipped && <div>Last skipped: {new Date(schedule.last_skipped).toLocaleString()}</div>}
        {schedule.inputs.map((input, index) => <div key={index}>Input {index + 1}: {input.kind === 'local' ? 'local file' : 'vault input'} {input.path}{input.sheet_name ? `, sheet ${input.sheet_name}` : ''}</div>)}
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
        {schedule.last_result && <div role={['failed', 'blocked', 'interrupted', 'delivery_failed', 'passphrase_required', 'folder_reauthorization_required'].includes(schedule.last_result.status) ? 'alert' : 'status'}>
          Last result: {schedule.last_result.status}{schedule.last_result.message ? ` — ${schedule.last_result.message}` : ''}{schedule.last_result.run_id ? ` (${schedule.last_result.run_id})` : ''}{schedule.last_result.delivery_path ? `; saved to ${schedule.last_result.delivery_path}` : ''}
        </div>}
      </div>
      <div className="history-actions">
        {schedule.state === 'active' && <button disabled={busy} onClick={() => change(schedule, 'pause')}>Pause</button>}
        {schedule.state === 'paused' && <button disabled={busy} onClick={() => change(schedule, 'resume')}>Resume</button>}
        {schedule.state === 'paused' && schedule.output_folder && <button disabled={busy} onClick={() => reauthorizeFolder(schedule)}>Choose and authorize delivery folder</button>}
        {schedule.state === 'paused' && <button disabled={busy} onClick={() => change(schedule, 'skip')}>Skip due occurrence</button>}
        <button disabled={busy || schedule.state === 'running'} onClick={() => change(schedule, 'remove')}>Remove automatic schedule</button>
      </div>
    </div>)}
  </section>
}
