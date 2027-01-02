import { readBody } from './core.mjs'

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const RECOVERY_TOKEN = /^[0-9a-f]{64}$/
const MAX_MFA_AGE_SECONDS = 300
const MAX_MFA_FUTURE_SKEW_SECONDS = 30

async function hashRecoveryToken(token) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(token))
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
}

function respond(status, body) {
  return new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  })
}

function hasRecentMfaStepUp(assurance, factorTypes, now = Date.now()) {
  if (assurance?.currentLevel !== 'aal2' ||
      !Array.isArray(assurance.currentAuthenticationMethods)) return false
  const nowSeconds = Math.floor(now / 1000)
  return assurance.currentAuthenticationMethods.some(method =>
    method && typeof method === 'object' &&
    factorTypes.some(type => type === 'totp'
      ? ['totp', 'mfa/totp'].includes(method.method)
      : type === 'webauthn' && ['webauthn', 'mfa/webauthn'].includes(method.method)) &&
    Number.isFinite(method.timestamp) &&
    method.timestamp >= nowSeconds - MAX_MFA_AGE_SECONDS &&
    method.timestamp <= nowSeconds + MAX_MFA_FUTURE_SKEW_SECONDS
  )
}

export async function handleDeletionJobRequest(request, deps) {
  if (request.method !== 'POST') return respond(405, { error: 'Method not allowed' })
  if (!/^application\/json(?:\s*;|$)/i.test(request.headers.get('content-type') || '')) {
    return respond(415, { error: 'JSON required' })
  }
  let body
  try {
    body = await readBody(request)
  } catch {
    return respond(400, { error: 'Invalid request body' })
  }
  const validKeys = body?.action === 'start'
    ? ['action', 'password', 'confirm_text', 'recovery_token']
    : body?.action === 'status'
      ? ['action', 'recovery_token', 'job_id']
      : body?.action === 'find'
        ? ['action', 'recovery_token', 'user_id']
        : []
  if (!body || typeof body !== 'object' || Array.isArray(body) ||
      !['start', 'status', 'find'].includes(body.action) ||
      Object.keys(body).some(key => !validKeys.includes(key)) ||
      typeof body.recovery_token !== 'string' || !RECOVERY_TOKEN.test(body.recovery_token) ||
      (body.action === 'start' &&
       (typeof body.password !== 'string' || !body.password || body.confirm_text !== 'DELETE MY ACCOUNT')) ||
      (body.action === 'status' &&
       (typeof body.job_id !== 'string' || !UUID.test(body.job_id)))) {
    return respond(400, { error: 'Invalid request' })
  }
  if (body.action === 'find' && (typeof body.user_id !== 'string' || !UUID.test(body.user_id))) {
    return respond(400, { error: 'Invalid request' })
  }
  try {
    const recoveryHash = await hashRecoveryToken(body.recovery_token)
    if (body.action === 'find') {
      const result = await deps.findJob(body.user_id, recoveryHash)
      if (result === null) return respond(404, { error: 'Deletion job not found' })
      if (!result || typeof result.job_id !== 'string' || !UUID.test(result.job_id) ||
          !['awaiting_local', 'ready', 'processing', 'needs_review', 'completed'].includes(result.status) ||
          typeof result.database_deleted !== 'boolean') {
        throw new Error('Invalid deletion job lookup result')
      }
      return respond(200, {
        job_id: result.job_id,
        status: result.status,
        database_deleted: result.database_deleted,
      })
    }
    if (body.action === 'status') {
      const result = await deps.getStatus(body.job_id, recoveryHash)
      if (result === null) return respond(404, { error: 'Deletion job not found' })
      if (!result || result.job_id !== body.job_id ||
          !['awaiting_local', 'ready', 'processing', 'needs_review', 'completed'].includes(result.status)) {
        throw new Error('Invalid status result')
      }
      return respond(200, { job_id: result.job_id, status: result.status })
    }
    const bearer = /^Bearer ([^\s]+)$/i.exec(request.headers.get('authorization') || '')
    if (!bearer) return respond(401, { error: 'Authentication required' })
    const user = await deps.getUser(bearer[1])
    if (!user || typeof user.id !== 'string' || !UUID.test(user.id) ||
        typeof user.email !== 'string' || !user.email) {
      return respond(401, { error: 'Authentication required' })
    }
    if (!await deps.verifyPassword(user, body.password)) {
      return respond(401, { error: 'Unable to verify credentials' })
    }
    const factorTypes = await deps.getVerifiedMfaFactorTypes(user.id)
    if (!Array.isArray(factorTypes) || factorTypes.some(type =>
      !['totp', 'phone', 'webauthn'].includes(type)
    )) throw new Error('Invalid MFA result')
    if (factorTypes.length) {
      const supportedFactors = factorTypes.filter(type => ['totp', 'webauthn'].includes(type))
      if (!supportedFactors.length) {
        return respond(409, { status: 'mfa_method_not_supported' })
      }
      const assurance = await deps.getAssuranceLevel(bearer[1])
      if (!hasRecentMfaStepUp(assurance, supportedFactors)) {
        return respond(409, { status: 'mfa_step_up_required' })
      }
    }

    const result = await deps.createJob(user.id, recoveryHash)
    if (!result || typeof result.status !== 'string' ||
        !['awaiting_local', 'ready', 'processing', 'needs_review', 'completed',
          'storage_review_required', 'storage_writes_pending',
          'shared_data_review_required', 'recovery_review_required',
          'billing_review_required'].includes(result.status)) {
      throw new Error('Invalid job result')
    }
    if (!['storage_review_required', 'storage_writes_pending',
      'shared_data_review_required', 'recovery_review_required',
      'billing_review_required'].includes(result.status) &&
        (typeof result.job_id !== 'string' || !UUID.test(result.job_id))) {
      throw new Error('Invalid job ID')
    }
    return respond(200, result.job_id
      ? { status: result.status, job_id: result.job_id, user_id: user.id, email: user.email }
      : { status: result.status })
  } catch {
    deps.logError('Deletion job request failed')
    return respond(503, { error: 'Deletion service unavailable' })
  }
}

export function deletionJobDependencies(authDeps, admin) {
  async function rpc(name, args) {
    const { data, error } = await admin.rpc(name, args)
    if (error) throw new Error('Deletion job RPC failed')
    return data
  }
  return {
    ...authDeps,
    async getVerifiedMfaFactorTypes(userId) {
      const { data, error } = await admin.auth.admin.mfa.listFactors({ userId })
      if (error || !Array.isArray(data?.factors) ||
          data.factors.some(factor =>
            !factor ||
            !['verified', 'unverified'].includes(factor.status) ||
            typeof factor.factor_type !== 'string' ||
            !['totp', 'phone', 'webauthn'].includes(factor.factor_type)
          )) {
        throw new Error('MFA lookup failed')
      }
      return data.factors
        .filter(factor => factor.status === 'verified')
        .map(factor => factor.factor_type)
    },
    createJob: (userId, recoveryHash) => rpc('falconbroom_create_deletion_job_guarded', {
      p_user_id: userId, p_recovery_hash: recoveryHash,
    }),
    localComplete: (userId, jobId, recoveryHash) => rpc('falconbroom_deletion_local_complete', {
      p_user_id: userId, p_job_id: jobId, p_recovery_hash: recoveryHash,
    }),
    getStatus: (jobId, recoveryHash) => rpc('falconbroom_deletion_job_status', {
      p_job_id: jobId, p_recovery_hash: recoveryHash,
    }),
    findJob: (userId, recoveryHash) => rpc('falconbroom_find_deletion_job', {
      p_user_id: userId, p_recovery_hash: recoveryHash,
    }),
  }
}
