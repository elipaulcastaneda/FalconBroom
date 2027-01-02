import test from 'node:test'
import assert from 'node:assert/strict'
import { handleManagedStorageWrite } from './write.mjs'

const userId = '6a0d1258-0950-4bbb-a829-0d5718c47e9e'
const leaseId = '3b87c304-bef2-4c79-8ebd-bf26426467aa'
const origin = 'https://falconbroom.com'

function request({
  method = 'POST',
  key = 'uploads/input.csv',
  body = 'id,value\n1,ok\n',
  headers = {},
} = {}) {
  return new Request('https://example.invalid/account-storage', {
    method,
    headers: {
      Authorization: 'Bearer signed-in-token',
      Origin: origin,
      'Content-Type': 'text/csv',
      'X-FalconBroom-Object-Key': key,
      ...headers,
    },
    body: method === 'POST' ? body : undefined,
  })
}

function dependencies(overrides = {}) {
  const calls = []
  return {
    calls,
    enabled: true,
    bucket: 'falconbroom-account-data',
    allowedOrigins: new Set([origin]),
    getUser: async token => {
      calls.push(['user', token])
      return { id: userId }
    },
    beginWrite: async (...args) => {
      calls.push(['begin', ...args])
      return { status: 'started', lease_id: leaseId }
    },
    uploadObject: async (...args) => calls.push(['upload', ...args]),
    finishWrite: async (...args) => {
      calls.push(['finish', ...args])
      return true
    },
    abortWrite: async (...args) => {
      calls.push(['abort', ...args])
      return true
    },
    logError: message => calls.push(['log', message]),
    ...overrides,
  }
}

test('managed upload uses a user-prefixed key and commits its write lease', async () => {
  const deps = dependencies()
  const response = await handleManagedStorageWrite(request(), deps)
  assert.equal(response.status, 201)
  assert.deepEqual(await response.json(), { object_key: 'uploads/input.csv' })
  assert.deepEqual(deps.calls.map(call => call[0]), ['user', 'begin', 'upload', 'finish'])
  assert.deepEqual(deps.calls[1], ['begin', userId, 'falconbroom-account-data', `${userId}/uploads/input.csv`])
})

test('deletion reservations, unknown Storage, and existing keys block uploads', async () => {
  for (const [result, status] of [
    [{ status: 'deletion_pending' }, 423],
    [{ status: 'storage_review_required' }, 409],
    [{ status: 'object_exists' }, 409],
    [{ status: 'storage_bucket_unavailable' }, 503],
  ]) {
    const deps = dependencies({ beginWrite: async () => result })
    const response = await handleManagedStorageWrite(request(), deps)
    assert.equal(response.status, status)
    assert.ok(!deps.calls.some(call => call[0] === 'upload'))
  }
})

test('authentication, origin, path and content-type checks fail before writing', async () => {
  const unauthenticated = await handleManagedStorageWrite(
    request({ headers: { Authorization: '' } }), dependencies(),
  )
  assert.equal(unauthenticated.status, 401)

  const disallowedOrigin = await handleManagedStorageWrite(
    request({ headers: { Origin: 'https://attacker.invalid' } }), dependencies(),
  )
  assert.equal(disallowedOrigin.status, 403)

  for (const key of ['../other', 'a//b', 'a/./b', 'a/../b', '/absolute', 'a\\b']) {
    const deps = dependencies()
    const response = await handleManagedStorageWrite(request({ key }), deps)
    assert.equal(response.status, 400, key)
    assert.ok(!deps.calls.some(call => call[0] === 'begin'))
  }

  const badType = await handleManagedStorageWrite(
    request({ headers: { 'Content-Type': 'text/csv; charset=utf-8' } }), dependencies(),
  )
  assert.equal(badType.status, 400)
})

test('invalid bodies release a lease, but ambiguous uploads keep the lease for operator review', async () => {
  const empty = dependencies()
  assert.equal((await handleManagedStorageWrite(request({ body: '' }), empty)).status, 400)
  assert.ok(empty.calls.some(call => call[0] === 'abort'))

  const ambiguous = dependencies({
    uploadObject: async () => { throw new Error('provider detail') },
    abortWrite: async (...args) => {
      ambiguous.calls.push(['abort', ...args])
      return false
    },
  })
  const response = await handleManagedStorageWrite(request(), ambiguous)
  assert.equal(response.status, 503)
  assert.ok(ambiguous.calls.some(call => call[0] === 'abort'))
  assert.ok(!ambiguous.calls.some(call => call[0] === 'finish'))
  assert.doesNotMatch(await response.text(), /provider detail/)
})

test('preflight is restricted to configured origins', async () => {
  const deps = dependencies()
  const accepted = await handleManagedStorageWrite(request({
    method: 'OPTIONS',
    headers: { Origin: origin },
  }), deps)
  assert.equal(accepted.status, 204)
  assert.equal(accepted.headers.get('Access-Control-Allow-Origin'), origin)

  const denied = await handleManagedStorageWrite(request({
    method: 'OPTIONS',
    headers: { Origin: 'https://attacker.invalid' },
  }), deps)
  assert.equal(denied.status, 403)
})
