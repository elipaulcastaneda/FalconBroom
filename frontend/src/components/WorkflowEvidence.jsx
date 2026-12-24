import React, { useState } from 'react'
import { evidenceFor, formatEvidence } from '../workflowEvidence.mjs'

export default function WorkflowEvidence({ run }) {
  const [format, setFormat] = useState('html')
  const [preview, setPreview] = useState(false)
  const report = JSON.stringify(evidenceFor(run), null, 2)

  function download() {
    if (!window.confirm('Save an unencrypted report? It can contain sensitive filenames, column names and quality information.')) return
    const { text, type } = formatEvidence(run, format)
    const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }))
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${run.id}-evidence.${format}`
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return <details onToggle={event => setPreview(event.currentTarget.open)}>
    <summary>Evidence report</summary>
    <p>Based on saved history; not a signature or proof of delivery. No row values are included, but names, hashes, column labels and findings can be sensitive. Exports are unencrypted.</p>
    {preview && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{report}</pre>}
    <label>Report format <select value={format} onChange={event => setFormat(event.target.value)}>
      <option value="html">HTML</option><option value="json">JSON</option><option value="md">Markdown</option>
    </select></label>
    <button type="button" onClick={download}>Save report</button>
  </details>
}
