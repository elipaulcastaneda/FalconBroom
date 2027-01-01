import React, { useState } from 'react'
import { BACKEND } from '../config'

const BACKUP_URL = `${BACKEND}/account/vault-backup`

export default function AccountVaultBackup({ request }) {
  const [passphrase, setPassphrase] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [backupFile, setBackupFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')

  function validatePassphrase() {
    if (Array.from(passphrase).length < 20 || new TextEncoder().encode(passphrase).length > 1024) {
      throw new Error('Use a passphrase of at least 20 characters and at most 1024 UTF-8 bytes.')
    }
  }

  async function exportBackup() {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      validatePassphrase()
      if (passphrase !== confirmation) throw new Error('The passphrases do not match.')
      if (typeof window.showSaveFilePicker !== 'function') {
        throw new Error('A browser with file saving support is required to export this backup.')
      }
      const handle = await window.showSaveFilePicker({
        suggestedName: 'falconbroom-account-backup.fbaccountbackup',
        types: [{
          description: 'FalconBroom encrypted account backup',
          accept: { 'application/octet-stream': ['.fbaccountbackup'] },
        }],
      })
      const response = await request(`${BACKUP_URL}/export`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ passphrase }),
      })
      if (!response.ok) {
        let detail = ''
        try { detail = (await response.json())?.detail || '' } catch {}
        throw new Error(detail || `Backup export failed (${response.status}).`)
      }
      const writable = await handle.createWritable()
      try {
        if (response.body) await response.body.pipeTo(writable)
        else {
          await writable.write(await response.blob())
          await writable.close()
        }
      } catch (writeError) {
        await writable.abort(writeError)
        throw writeError
      }
      setStatus('Encrypted account backup saved. Keep the passphrase separate; it cannot be recovered.')
      setPassphrase('')
      setConfirmation('')
    } catch (exportError) {
      if (exportError?.name !== 'AbortError') setError(String(exportError.message || exportError))
    } finally {
      setBusy(false)
    }
  }

  async function restoreBackup() {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      validatePassphrase()
      if (!backupFile) throw new Error('Choose a FalconBroom account backup file.')
      const body = new FormData()
      body.append('backup_file', backupFile)
      body.append('passphrase', passphrase)
      const response = await request(`${BACKUP_URL}/restore`, { method: 'POST', body })
      const result = await response.json()
      if (!response.ok) throw new Error(result?.detail || `Backup restore failed (${response.status}).`)
      setStatus(`Restore complete: ${result.imported} file(s) restored; ${result.skipped_existing} existing file(s) left unchanged.`)
      setBackupFile(null)
      setPassphrase('')
    } catch (restoreError) {
      setError(String(restoreError.message || restoreError))
    } finally {
      setBusy(false)
    }
  }

  return <section>
    <h4>Encrypted account backup</h4>
    <p>Export or merge your account-owned cloud vault files using a separate passphrase. Existing files are never replaced. This does not recover the server encryption key, sign-in credentials, or local-helper pairing credentials; helpers must be paired again after recovery.</p>
    <label>Backup passphrase <input type="password" autoComplete="new-password" value={passphrase} disabled={busy} onChange={event => setPassphrase(event.target.value)} /></label>
    <label>Confirm passphrase for export <input type="password" autoComplete="new-password" value={confirmation} disabled={busy} onChange={event => setConfirmation(event.target.value)} /></label>
    <button disabled={busy || !passphrase || passphrase !== confirmation} onClick={exportBackup}>Export encrypted account backup</button>
    <label>Backup file to restore <input type="file" accept=".fbaccountbackup,application/octet-stream" disabled={busy} onChange={event => setBackupFile(event.target.files?.[0] || null)} /></label>
    <button disabled={busy || !passphrase || !backupFile} onClick={restoreBackup}>Restore missing account files</button>
    {status && <p role="status">{status}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
}
