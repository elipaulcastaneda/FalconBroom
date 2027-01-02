import test from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import { deletionRouter } from './router.mjs'

if (!globalThis.crypto) globalThis.crypto = webcrypto
const testUrl = 'https://zthtkoekvxplppxanwiu.supabase.co'
const secret = 'a'.repeat(64)

function setup(
  url,
  enableAccountDeletion,
  workerSecret = secret,
  expectedProjectUrl = testUrl,
  storageMode = 'permanently_disabled',
  storageBucket,
) {
  const calls = []
  const route = deletionRouter({
    config: { url, anonKey: 'public', serviceKey: 'server' },
    enableAccountDeletion,
    expectedProjectUrl,
    storageMode,
    storageBucket,
    workerSecret,
    createClient: () => ({
      auth: {},
      rpc: async (name, args) => {
        calls.push([name, args])
        return {
          data: name === 'falconbroom_deletion_local_complete' ? true
            : name === 'falconbroom_purge_completed_deletion_jobs' ? 0 : null,
          error: null,
        }
      },
    }),
    logError: () => {},
  })
  return { route, calls }
}

function request(path, headers = {}, body = '{}') {
  return new Request(`https://example.invalid/functions/v1/delete-account${path}`, {
    method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body,
  })
}

test('destructive routes require explicit enablement, exact project binding and a safe Storage mode', async () => {
  for (const [url, flag, expected, storageMode] of [
    [testUrl, undefined, testUrl, 'permanently_disabled'],
    ['https://other.invalid', '1', testUrl, 'permanently_disabled'],
    [testUrl, 'true', testUrl, 'permanently_disabled'],
    [testUrl, '1', 'https://other.invalid', 'permanently_disabled'],
    [testUrl, '1', testUrl, 'enabled'],
    [testUrl, '1', testUrl, 'managed'],
  ]) {
    const { route, calls } = setup(url, flag, secret, expected, storageMode)
    assert.equal((await route(request('/worker', { 'x-falconbroom-worker-secret': secret }))).status, 503)
    assert.equal((await route(request(''))).status, 401)
    assert.deepEqual(calls, [])
  }
  const { route } = setup(testUrl, '1', secret, testUrl, 'managed', 'falconbroom-account-data')
  assert.equal((await route(request('/worker', { 'x-falconbroom-worker-secret': secret }))).status, 200)
  for (const workerSecret of ['', 'short', 'a'.repeat(513)]) {
    const { route, calls } = setup(testUrl, '1', workerSecret)
    assert.equal((await route(request(''))).status, 401)
    assert.equal((await route(request('/worker', { 'x-falconbroom-worker-secret': workerSecret }))).status, 503)
    assert.deepEqual(calls, [])
  }
})

test('test worker requires its secret before claiming and jobs still validate requests', async () => {
  const { route, calls } = setup(testUrl, '1')
  assert.equal((await route(request('/worker', { 'x-falconbroom-worker-secret': 'incorrect' }))).status, 401)
  assert.equal((await route(request(''))).status, 400)
  assert.deepEqual(calls, [])
  const result = await route(request('/worker', { 'x-falconbroom-worker-secret': secret }))
  assert.deepEqual(await result.json(), { status: 'idle' })
  assert.deepEqual(calls, [
    ['falconbroom_purge_completed_deletion_jobs', {}],
    ['falconbroom_claim_deletion_job', {}],
  ])
})

test('only the worker secret can use the local-cleanup acknowledgement route', async () => {
  const { route, calls } = setup(testUrl, '1')
  const body = JSON.stringify({
    user_id: '6a0d1258-0950-4bbb-a829-0d5718c47e9e',
    job_id: '3b87c304-bef2-4c79-8ebd-bf26426467aa',
    recovery_hash: 'b'.repeat(64),
  })
  assert.equal((await route(request('/worker/local-complete', {}, body))).status, 401)
  const accepted = await route(request(
    '/worker/local-complete',
    { 'x-falconbroom-worker-secret': secret },
    body,
  ))
  assert.equal(accepted.status, 200)
  assert.deepEqual(calls, [[
    'falconbroom_deletion_local_complete',
    {
      p_user_id: '6a0d1258-0950-4bbb-a829-0d5718c47e9e',
      p_job_id: '3b87c304-bef2-4c79-8ebd-bf26426467aa',
      p_recovery_hash: 'b'.repeat(64),
    },
  ]])
})
