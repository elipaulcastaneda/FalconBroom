import { BACKEND } from './config'
import supabase from './supabaseClient'

const HELPER_ORIGIN = 'http://127.0.0.1:47652'
const HELPER_HEADER = { 'X-FalconBroom-Local-Helper': '1' }

async function helperRequest(path, options = {}) {
  let response
  try {
    response = await fetch(`${HELPER_ORIGIN}${path}`, {
      ...options,
      mode: 'cors',
      credentials: 'omit',
      cache: 'no-store',
      headers: { ...HELPER_HEADER, ...(options.headers || {}) },
    })
  } catch {
    throw new Error('The optional local-folder helper is not running on this computer.')
  }
  if (!response.ok) {
    let detail = ''
    try { detail = (await response.json())?.detail || '' } catch {}
    throw new Error(detail || `Local-folder helper request failed (${response.status})`)
  }
  return response.json()
}

export function getLocalFolderHelperStatus() {
  return helperRequest('/v1/status')
}

export async function pairLocalFolderHelper(accountId, deviceName) {
  const [status, sessionResult] = await Promise.all([
    getLocalFolderHelperStatus(),
    supabase.auth.getSession(),
  ])
  if (status.paired) throw new Error('This local helper is already paired.')
  if (!status.pairing_code) throw new Error('The helper pairing code expired. Restart the helper and try again.')
  const accessToken = sessionResult?.data?.session?.access_token
  if (!accessToken) throw new Error('Your FalconBroom sign-in expired. Sign in again before pairing.')
  return helperRequest('/v1/pair', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      pairing_code: status.pairing_code,
      api_url: BACKEND,
      access_token: accessToken,
      account_id: accountId,
      device_name: deviceName,
    }),
  })
}

export function getLocalFolderHelperFolders() {
  return helperRequest('/v1/folders')
}

export function getLocalFolderHelperFiles() {
  return helperRequest('/v1/files')
}

export function getLocalSQLiteHelperDatabases() {
  return helperRequest('/v1/sqlite-databases')
}

export function getLocalFolderHelperDeliveryFolders() {
  return helperRequest('/v1/delivery-folders')
}

export function chooseLocalFolderForHelper() {
  return helperRequest('/v1/folders', { method: 'POST' })
}

export function chooseLocalDeliveryFolderForHelper() {
  return helperRequest('/v1/delivery-folders', { method: 'POST' })
}

export function chooseLocalFileForHelper() {
  return helperRequest('/v1/files', { method: 'POST' })
}

export function chooseLocalSQLiteDatabaseForHelper() {
  return helperRequest('/v1/sqlite-databases', { method: 'POST' })
}

export function getLocalSQLiteHelperTables(databaseId) {
  return helperRequest(`/v1/sqlite-databases/${encodeURIComponent(databaseId)}/tables`)
}

export function snapshotLocalSQLiteHelperTable(databaseId, tableName) {
  return helperRequest(`/v1/sqlite-databases/${encodeURIComponent(databaseId)}/snapshot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ table_name: tableName }),
  })
}

export function removeLocalFolderHelperFolder(folderId) {
  return helperRequest(`/v1/folders/${encodeURIComponent(folderId)}`, { method: 'DELETE' })
}

export function removeLocalFolderHelperFile(fileId) {
  return helperRequest(`/v1/files/${encodeURIComponent(fileId)}`, { method: 'DELETE' })
}

export function removeLocalSQLiteHelperDatabase(databaseId) {
  return helperRequest(`/v1/sqlite-databases/${encodeURIComponent(databaseId)}`, { method: 'DELETE' })
}

export function removeLocalFolderHelperDeliveryFolder(folderId) {
  return helperRequest(`/v1/delivery-folders/${encodeURIComponent(folderId)}`, { method: 'DELETE' })
}

export function unpairLocalFolderHelper() {
  return helperRequest('/v1/unpair', { method: 'POST' })
}
