import test from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import {
  handleDeletionLocalCompleteRequest,
  handleDeletionWorkerRequest,
} from './worker-http.mjs'
import { deletionWorkerDependencies } from './worker.mjs'

if (!globalThis.crypto) globalThis.crypto = webcrypto
const secret = 'a'.repeat(64)
const request = value => new Request('https://example.invalid', {
  method: 'POST', headers: { 'x-falconbroom-worker-secret': value },
})

test('worker requires explicit enablement and the server secret', async () => {
  let claims = 0
  const deps = {
    enabled: false, secret,
    worker: { purgeCompletedJobs: async () => 0, claim: async () => { claims++; return null } },
    logError() {},
  }
  assert.equal((await handleDeletionWorkerRequest(request(secret), deps)).status, 503)
  deps.enabled = 'false'
  assert.equal((await handleDeletionWorkerRequest(request(secret), deps)).status, 503)
  deps.enabled = true
  assert.equal((await handleDeletionWorkerRequest(request('incorrect'), deps)).status, 401)
  assert.equal(claims, 0)
  const result = await handleDeletionWorkerRequest(request(secret), deps)
  assert.equal(result.status, 200)
  assert.deepEqual(await result.json(), { status: 'idle' })
  assert.equal(claims, 1)
})

test('worker failures do not expose provider details', async () => {
  const logs = []
  const response = await handleDeletionWorkerRequest(request(secret), {
    enabled: true, secret,
    worker: {
      purgeCompletedJobs: async () => 0,
      claim: async () => { throw new Error('private data') },
    },
    logError: message => logs.push(message),
  })
  assert.equal(response.status, 503)
  assert.doesNotMatch(await response.text(), /private data/)
  assert.deepEqual(logs, ['Deletion worker request failed'])
})

test('real dependencies return unavailable when retention cleanup is unavailable', async () => {
  let rpcCalled = false
  const worker = deletionWorkerDependencies({
    rpc: async () => { rpcCalled = true; throw new Error('unexpected RPC') },
  }, () => {})
  const response = await handleDeletionWorkerRequest(request(secret), {
    enabled: true, secret, worker, logError() {},
  })
  assert.equal(response.status, 503)
  assert.equal(rpcCalled, true)
})

test('worker purges expired completed metadata before claiming the next job', async () => {
  const calls = []
  const response = await handleDeletionWorkerRequest(request(secret), {
    enabled: true, secret,
    worker: {
      purgeCompletedJobs: async () => { calls.push('purge'); return 2 },
      claim: async () => { calls.push('claim'); return null },
    },
    logError() {},
  })
  assert.equal(response.status, 200)
  assert.deepEqual(calls, ['purge', 'claim'])
})

test('only the trusted worker secret can acknowledge completed local cleanup', async () => {
  const calls = []
  const body = {
    user_id: '6a0d1258-0950-4bbb-a829-0d5718c47e9e',
    job_id: '3b87c304-bef2-4c79-8ebd-bf26426467aa',
    recovery_hash: 'b'.repeat(64),
  }
  const makeRequest = (secretValue, value = body) => new Request(
    'https://example.invalid/worker/local-complete',
    {
      method: 'POST',
      headers: {
        'x-falconbroom-worker-secret': secretValue,
        'content-type': 'application/json',
      },
      body: JSON.stringify(value),
    },
  )
  const deps = {
    enabled: true,
    secret,
    jobs: {
      localComplete: async (...args) => { calls.push(args); return true },
    },
    logError() {},
  }
  assert.equal((await handleDeletionLocalCompleteRequest(makeRequest('wrong'), deps)).status, 401)
  assert.equal((await handleDeletionLocalCompleteRequest(
    makeRequest(secret, { ...body, extra: true }),
    deps,
  )).status, 400)
  const accepted = await handleDeletionLocalCompleteRequest(makeRequest(secret), deps)
  assert.equal(accepted.status, 200)
  assert.deepEqual(calls, [[body.user_id, body.job_id, body.recovery_hash]])
})
