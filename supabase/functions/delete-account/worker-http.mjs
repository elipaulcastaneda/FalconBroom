import { readBody } from './core.mjs'
import { processDeletionJob } from './worker.mjs'

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const HASH = /^[0-9a-f]{64}$/

function respond(status, body) {
  return new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

async function sameSecret(expected, supplied) {
  const encoder = new TextEncoder()
  const expectedHash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(expected)))
  const suppliedHash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(supplied)))
  let different = 0
  for (let i = 0; i < expectedHash.length; i++) different |= expectedHash[i] ^ suppliedHash[i]
  return different === 0
}

// Opt-in is not a substitute for actually isolating privileged Storage writes
// before and throughout every job.
export async function handleDeletionWorkerRequest(request, { enabled, secret, worker, logError }) {
  if (enabled !== true || typeof secret !== 'string' || secret.length < 32) {
    return respond(503, { error: 'Deletion worker unavailable' })
  }
  if (request.method !== 'POST') return respond(405, { error: 'Method not allowed' })
  const supplied = request.headers.get('x-falconbroom-worker-secret') || ''
  if (supplied.length > 512 || !await sameSecret(secret, supplied)) {
    return respond(401, { error: 'Authentication required' })
  }
  try {
    const purged = await worker.purgeCompletedJobs()
    if (!Number.isSafeInteger(purged) || purged < 0) {
      throw new Error('Invalid deletion retention result')
    }
    const result = await processDeletionJob(worker)
    return respond(200, result)
  } catch {
    logError('Deletion worker request failed')
    return respond(503, { error: 'Deletion worker unavailable' })
  }
}

export async function handleDeletionLocalCompleteRequest(
  request,
  { enabled, secret, jobs, logError },
) {
  if (enabled !== true || typeof secret !== 'string' || secret.length < 32 || secret.length > 512) {
    return respond(503, { error: 'Deletion worker unavailable' })
  }
  if (request.method !== 'POST') return respond(405, { error: 'Method not allowed' })
  if (!/^application\/json(?:\s*;|$)/i.test(request.headers.get('content-type') || '')) {
    return respond(415, { error: 'JSON required' })
  }
  const supplied = request.headers.get('x-falconbroom-worker-secret') || ''
  if (supplied.length > 512 || !await sameSecret(secret, supplied)) {
    return respond(401, { error: 'Authentication required' })
  }
  let body
  try {
    body = await readBody(request)
  } catch {
    return respond(400, { error: 'Invalid request body' })
  }
  if (
    !body || typeof body !== 'object' || Array.isArray(body) ||
    Object.keys(body).some(key => !['user_id', 'job_id', 'recovery_hash'].includes(key)) ||
    Object.keys(body).length !== 3 ||
    typeof body.user_id !== 'string' || !UUID.test(body.user_id) ||
    typeof body.job_id !== 'string' || !UUID.test(body.job_id) ||
    typeof body.recovery_hash !== 'string' || !HASH.test(body.recovery_hash)
  ) {
    return respond(400, { error: 'Invalid request' })
  }
  try {
    const accepted = await jobs.localComplete(body.user_id, body.job_id, body.recovery_hash)
    if (typeof accepted !== 'boolean') throw new Error('Invalid local completion result')
    if (!accepted) return respond(404, { error: 'Deletion job not found' })
    return respond(200, { status: 'accepted', job_id: body.job_id })
  } catch {
    logError('Deletion local-completion acknowledgement failed')
    return respond(503, { error: 'Deletion worker unavailable' })
  }
}
