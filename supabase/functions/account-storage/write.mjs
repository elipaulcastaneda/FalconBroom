const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const BUCKET = 'falconbroom-account-data'
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024

function response(status, body, origin = null) {
  const headers = {
    'Content-Type': 'application/json',
    'Cache-Control': 'no-store',
  }
  if (origin) {
    headers['Access-Control-Allow-Origin'] = origin
    headers['Vary'] = 'Origin'
  }
  return new Response(JSON.stringify(body), { status, headers })
}

function objectKey(value) {
  if (typeof value !== 'string' || !value || value.length > 512 ||
      value.startsWith('/') || value.includes('\\')) return false
  return value.split('/').every(part =>
    part.length > 0 && part !== '.' && part !== '..' &&
    /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(part)
  )
}

async function readUpload(request) {
  if (!request.body) throw new Error('Upload body is required')
  const declaredLength = request.headers.get('content-length')
  if (declaredLength && (!/^\d+$/.test(declaredLength) || Number(declaredLength) > MAX_UPLOAD_BYTES)) {
    throw new RangeError('Upload exceeds the size limit')
  }
  const reader = request.body.getReader()
  const chunks = []
  let length = 0
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      length += value.byteLength
      if (length > MAX_UPLOAD_BYTES) {
        await reader.cancel()
        throw new RangeError('Upload exceeds the size limit')
      }
      chunks.push(value)
    }
  } finally {
    reader.releaseLock()
  }
  if (!length) throw new Error('Upload body is empty')
  const bytes = new Uint8Array(length)
  let offset = 0
  for (const chunk of chunks) {
    bytes.set(chunk, offset)
    offset += chunk.byteLength
  }
  return bytes
}

export async function handleManagedStorageWrite(request, deps) {
  if (request.method === 'OPTIONS') {
    const origin = request.headers.get('origin')
    if (!origin || !deps.allowedOrigins.has(origin)) {
      return response(403, { error: 'Origin not allowed' })
    }
    return new Response(null, {
      status: 204,
      headers: {
        'Access-Control-Allow-Origin': origin,
        'Access-Control-Allow-Headers': 'authorization, apikey, content-type, x-falconbroom-object-key',
        'Access-Control-Allow-Methods': 'POST, OPTIONS',
        'Access-Control-Max-Age': '600',
        'Vary': 'Origin',
      },
    })
  }
  const origin = request.headers.get('origin')
  if (origin && !deps.allowedOrigins.has(origin)) {
    return response(403, { error: 'Origin not allowed' })
  }
  const corsOrigin = origin || null
  if (deps.enabled !== true || deps.bucket !== BUCKET ||
      !(deps.allowedOrigins instanceof Set) || !deps.allowedOrigins.size) {
    return response(503, { error: 'Managed Storage is not enabled' }, corsOrigin)
  }
  if (request.method !== 'POST') {
    return response(405, { error: 'Method not allowed' }, corsOrigin)
  }
  const bearer = /^Bearer ([^\s]+)$/i.exec(request.headers.get('authorization') || '')
  if (!bearer) return response(401, { error: 'Authentication required' }, corsOrigin)

  let user
  try {
    user = await deps.getUser(bearer[1])
  } catch {
    deps.logError('Managed Storage identity verification failed')
    return response(503, { error: 'Managed Storage is unavailable' }, corsOrigin)
  }
  if (!user || typeof user.id !== 'string' || !UUID.test(user.id)) {
    return response(401, { error: 'Authentication required' }, corsOrigin)
  }

  const key = request.headers.get('x-falconbroom-object-key')
  if (!objectKey(key)) return response(400, { error: 'Invalid object key' }, corsOrigin)
  const name = `${user.id.toLowerCase()}/${key}`
  const contentType = request.headers.get('content-type') || 'application/octet-stream'
  if (contentType.length > 127 || !/^[A-Za-z0-9!#$&^_.+-]+\/[A-Za-z0-9!#$&^_.+-]+$/.test(contentType)) {
    return response(400, { error: 'Invalid content type' }, corsOrigin)
  }

  let lease
  try {
    lease = await deps.beginWrite(user.id, deps.bucket, name)
  } catch {
    deps.logError('Managed Storage write lease could not be acquired')
    return response(503, { error: 'Managed Storage is unavailable' }, corsOrigin)
  }
  if (!lease || typeof lease.status !== 'string') {
    deps.logError('Managed Storage returned an invalid write lease')
    return response(503, { error: 'Managed Storage is unavailable' }, corsOrigin)
  }
  if (lease.status === 'deletion_pending') {
    return response(423, { error: 'Account deletion is in progress' }, corsOrigin)
  }
  if (lease.status === 'storage_review_required') {
    return response(409, { error: 'Storage requires operator review' }, corsOrigin)
  }
  if (lease.status === 'storage_bucket_unavailable') {
    return response(503, { error: 'Managed Storage is not provisioned' }, corsOrigin)
  }
  if (lease.status === 'object_exists') {
    return response(409, { error: 'Object already exists' }, corsOrigin)
  }
  if (lease.status !== 'started' || typeof lease.lease_id !== 'string' ||
      !UUID.test(lease.lease_id)) {
    deps.logError('Managed Storage returned an invalid write lease')
    return response(503, { error: 'Managed Storage is unavailable' }, corsOrigin)
  }

  let bytes
  try {
    bytes = await readUpload(request)
  } catch (error) {
    try {
      if (!await deps.abortWrite(user.id, lease.lease_id)) {
        deps.logError('Managed Storage upload lease requires operator review')
      }
    } catch {
      deps.logError('Managed Storage upload lease cleanup failed')
    }
    return response(error instanceof RangeError ? 413 : 400, {
      error: error instanceof RangeError ? 'Upload exceeds the 20 MiB limit' : 'Upload body is invalid',
    }, corsOrigin)
  }

  try {
    await deps.uploadObject(deps.bucket, name, bytes, contentType)
  } catch {
    try {
      if (!await deps.abortWrite(user.id, lease.lease_id)) {
        deps.logError('Ambiguous managed Storage upload requires operator review')
      }
    } catch {
      deps.logError('Managed Storage upload lease cleanup failed')
    }
    deps.logError('Managed Storage upload failed')
    return response(503, { error: 'Managed Storage upload failed' }, corsOrigin)
  }

  try {
    if (!await deps.finishWrite(user.id, lease.lease_id)) {
      deps.logError('Stored object could not be registered; operator review is required')
      return response(503, { error: 'Stored object requires operator review' }, corsOrigin)
    }
  } catch {
    deps.logError('Stored object could not be registered; operator review is required')
    return response(503, { error: 'Stored object requires operator review' }, corsOrigin)
  }
  return response(201, { object_key: key }, corsOrigin)
}
