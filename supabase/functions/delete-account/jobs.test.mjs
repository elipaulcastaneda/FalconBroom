import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash, webcrypto } from 'node:crypto'
import { deletionJobDependencies, handleDeletionJobRequest } from './jobs.mjs'

if (!globalThis.crypto) globalThis.crypto = webcrypto
const userId = '6a0d1258-0950-4bbb-a829-0d5718c47e9e'
const jobId = '3b87c304-bef2-4c79-8ebd-bf26426467aa'
const token = 'b'.repeat(64)
const tokenHash = createHash('sha256').update(token).digest('hex')
const base = { action: 'start', password: 'synthetic', confirm_text: 'DELETE MY ACCOUNT', recovery_token: token }
const request = body => new Request('https://example.invalid', {
  method: 'POST',
  headers: { authorization: 'Bearer access', 'content-type': 'application/json' },
  body: JSON.stringify(body),
})
function fake(overrides = {}) {
  const calls = []
  return {
    calls,
    getUser: async token => { calls.push(['user', token]); return { id: userId, email: 'test@example.invalid' } },
    verifyPassword: async (user, password) => {
      calls.push(['password', user.id, password])
      return true
    },
    getVerifiedMfaFactorTypes: async id => { calls.push(['mfa', id]); return [] },
    getAssuranceLevel: async token => { calls.push(['aal', token]); return { currentLevel: 'aal2' } },
    createJob: async (...args) => { calls.push(['create', ...args]); return { status: 'awaiting_local', job_id: jobId } },
    localComplete: async (...args) => { calls.push(['complete', ...args]); return true },
    getStatus: async (...args) => { calls.push(['status', ...args]); return { status: 'completed', job_id: jobId } },
    findJob: async (...args) => { calls.push(['find', ...args]); return { status: 'awaiting_local', job_id: jobId, database_deleted: false } },
    logError: (...args) => calls.push(['log', ...args]),
    ...overrides,
  }
}

test('job creation uses only the verified account', async () => {
  const deps = fake()
  const result = await handleDeletionJobRequest(request(base), deps)
  assert.deepEqual(await result.json(), { status: 'awaiting_local', job_id: jobId, user_id: userId, email: 'test@example.invalid' })
  assert.deepEqual(deps.calls, [
    ['user', 'access'], ['password', userId, 'synthetic'], ['mfa', userId], ['create', userId, tokenHash],
  ])
})

test('client cannot nominate a target account and oversized bodies are rejected', async () => {
  const deps = fake()
  for (const body of [{ ...base, user_id: userId }, { ...base, password: 'x'.repeat(5000) }]) {
    assert.equal((await handleDeletionJobRequest(request(body), deps)).status, 400)
  }
  assert.deepEqual(deps.calls, [])
})

test('wrong password, missing MFA step-up, unsupported MFA and provider errors fail closed', async () => {
  const staleAssurance = {
    currentLevel: 'aal2',
    currentAuthenticationMethods: [{ method: 'totp', timestamp: 1 }],
  }
  for (const [overrides, status] of [
    [{ verifyPassword: async () => false }, 401],
    [{ getVerifiedMfaFactorTypes: async () => ['totp'], getAssuranceLevel: async () => ({ currentLevel: 'aal1' }) }, 409],
    [{ getVerifiedMfaFactorTypes: async () => ['totp'], getAssuranceLevel: async () => staleAssurance }, 409],
    [{ getVerifiedMfaFactorTypes: async () => ['phone'] }, 409],
    [{ getVerifiedMfaFactorTypes: async () => { throw new Error('private data') } }, 503],
    [{ getVerifiedMfaFactorTypes: async () => null }, 503],
    [{ getVerifiedMfaFactorTypes: async () => ['unknown'] }, 503],
  ]) {
    const deps = fake(overrides)
    const response = await handleDeletionJobRequest(request(base), deps)
    assert.equal(response.status, status)
    assert.doesNotMatch(await response.text(), /private data/)
    assert.ok(!deps.calls.some(call => call[0] === 'create' || call[0] === 'complete'))
  }
})

test('a verified, recent TOTP step-up permits job creation after password verification', async () => {
  const nowSeconds = Math.floor(Date.now() / 1000)
  const deps = fake({
    getVerifiedMfaFactorTypes: async id => { deps.calls.push(['mfa', id]); return ['totp'] },
    getAssuranceLevel: async token => {
      deps.calls.push(['aal', token])
      return {
        currentLevel: 'aal2',
        currentAuthenticationMethods: [{ method: 'mfa/totp', timestamp: nowSeconds }],
      }
    },
  })
  const response = await handleDeletionJobRequest(request(base), deps)
  assert.equal(response.status, 200)
  assert.ok(deps.calls.some(call => call[0] === 'create'))
  assert.ok(deps.calls.some(call => call[0] === 'aal' && call[1] === 'access'))
})

test('a verified, recent WebAuthn step-up permits job creation', async () => {
  const nowSeconds = Math.floor(Date.now() / 1000)
  const deps = fake({
    getVerifiedMfaFactorTypes: async () => ['webauthn'],
    getAssuranceLevel: async () => ({
      currentLevel: 'aal2',
      currentAuthenticationMethods: [{ method: 'mfa/webauthn', timestamp: nowSeconds }],
    }),
  })
  const response = await handleDeletionJobRequest(request(base), deps)
  assert.equal(response.status, 200)
  assert.ok(deps.calls.some(call => call[0] === 'create'))
})

test('shared or Storage blockers are reported without exposing provider fields', async () => {
  for (const status of [
    'storage_review_required', 'storage_writes_pending',
    'shared_data_review_required', 'recovery_review_required',
    'billing_review_required',
  ]) {
    const deps = fake({ createJob: async () => ({ status, private_detail: 'do not expose' }) })
    const response = await handleDeletionJobRequest(request(base), deps)
    assert.deepEqual(await response.json(), { status })
  }
})

test('client cannot acknowledge local cleanup through the public job route', async () => {
  const deps = fake()
  const response = await handleDeletionJobRequest(
    request({ ...base, action: 'local_complete', job_id: jobId }),
    deps,
  )
  assert.equal(response.status, 400)
  assert.ok(!deps.calls.some(call => call[0] === 'complete'))
})

test('status uses the recovery capability after the Auth session no longer exists', async () => {
  const deps = fake()
  const response = await handleDeletionJobRequest(request({ action: 'status', job_id: jobId, recovery_token: token }), deps)
  assert.deepEqual(await response.json(), { status: 'completed', job_id: jobId })
  assert.deepEqual(deps.calls, [['status', jobId, tokenHash]])
  const missing = fake({ getStatus: async () => null })
  assert.equal((await handleDeletionJobRequest(request({ action: 'status', job_id: jobId, recovery_token: token }), missing)).status, 404)
})

test('ambiguous start recovery finds a job using only its high-entropy recovery capability', async () => {
  const deps = fake()
  const response = await handleDeletionJobRequest(
    request({ action: 'find', user_id: userId, recovery_token: token }),
    deps,
  )
  assert.deepEqual(await response.json(), {
    job_id: jobId,
    status: 'awaiting_local',
    database_deleted: false,
  })
  assert.deepEqual(deps.calls, [['find', userId, tokenHash]])

  const missing = fake({ findJob: async () => null })
  assert.equal(
    (await handleDeletionJobRequest(
      request({ action: 'find', user_id: userId, recovery_token: token }),
      missing,
    )).status,
    404,
  )
})

test('MFA adapter returns verified factor types and fails closed on invalid results', async () => {
  let factors = [{ factor_type: 'totp', status: 'unverified' }]
  const deps = deletionJobDependencies({}, {
    auth: { admin: { mfa: { listFactors: async () => ({ data: { factors }, error: null }) } } },
  })
  assert.deepEqual(await deps.getVerifiedMfaFactorTypes(userId), [])
  factors = [{ factor_type: 'totp', status: 'verified' }]
  assert.deepEqual(await deps.getVerifiedMfaFactorTypes(userId), ['totp'])
  factors = [{ status: 'verified' }]
  await assert.rejects(deps.getVerifiedMfaFactorTypes(userId), /MFA lookup failed/)
})
