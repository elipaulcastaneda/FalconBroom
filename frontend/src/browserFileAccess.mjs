export async function saveResponseAsFile(request, url, suggestedName) {
  if (typeof window.showSaveFilePicker !== 'function') {
    throw new Error('Save to a chosen folder is not supported by this browser. Use the regular Download button instead.')
  }

  const handle = await window.showSaveFilePicker({ suggestedName })
  const response = await request(url, { method: 'GET', cache: 'no-store' })
  if (!response.ok) {
    let detail
    try {
      const body = await response.json()
      detail = body?.detail
    } catch {
      detail = ''
    }
    throw new Error(detail || `Could not download the file (${response.status})`)
  }

  const writable = await handle.createWritable()
  try {
    if (response.body) {
      await response.body.pipeTo(writable)
    } else {
      await writable.write(await response.blob())
      await writable.close()
    }
  } catch (error) {
    await writable.abort(error)
    throw error
  }
}
