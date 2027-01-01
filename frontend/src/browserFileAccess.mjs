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

export async function saveResponseToDirectory(request, url, suggestedName) {
  if (typeof window.showDirectoryPicker !== 'function') {
    throw new Error('Saving to a chosen folder is not supported by this browser. Use Save as… instead.')
  }
  const directory = await window.showDirectoryPicker({ mode: 'readwrite' })
  const filename = String(suggestedName || '')
  if (!filename || filename === '.' || filename === '..' || /[\\/\0]/.test(filename)) {
    throw new Error('The output filename is invalid.')
  }

  try {
    await directory.getFileHandle(filename, { create: false })
    throw new Error('A file with this name already exists in the selected folder.')
  } catch (error) {
    if (error?.name !== 'NotFoundError') throw error
  }

  const response = await request(url, { method: 'GET', cache: 'no-store' })
  if (!response.ok) {
    let detail = ''
    try { detail = (await response.json())?.detail || '' } catch {}
    throw new Error(detail || `Could not download the file (${response.status})`)
  }
  const handle = await directory.getFileHandle(filename, { create: true })
  const writable = await handle.createWritable()
  try {
    if (response.body) {
      await response.body.pipeTo(writable)
    } else {
      await writable.write(await response.blob())
      await writable.close()
    }
  } catch (error) {
    try {
      await writable.abort(error)
    } catch (abortError) {
      throw new Error(`Could not abort the incomplete output: ${String(abortError.message || abortError)}`)
    }
    throw new Error(`Could not finish saving; an incomplete file may remain in the selected folder. ${String(error.message || error)}`)
  }
  return filename
}
