import test from 'node:test'
import assert from 'node:assert/strict'
import {
  completeDeletionMfaStepUp,
  listDeletionMfaFactors,
  registerDeletionWebAuthnFactor,
} from '../src/accountDeletionMfa.mjs'

const factorId = '34e770dd-9ff9-416c-87fa-43b31d7ef225'
const webauthnFactorId = '44e770dd-9ff9-416c-87fa-43b31d7ef225'
const now = 1_700_000_000_000
const factor = { id: factorId, factor_type: 'totp', status: 'verified', friendly_name: 'Phone' }
const webauthnFactor = {
  id: webauthnFactorId, factor_type: 'webauthn', status: 'verified', friendly_name: 'Laptop',
}
const webauthnConfig = { rpId: 'falconbroom.com', rpOrigins: ['https://falconbroom.com'] }

function auth(overrides = {}) {
  const calls = []
  return {
    calls,
    mfa: {
      listFactors: async () => ({ data: { all: [factor] }, error: null }),
      challengeAndVerify: async value => {
        calls.push(['challengeAndVerify', value])
        return { data: { access_token: 'aal2-token', refresh_token: 'refresh' }, error: null }
      },
      getAuthenticatorAssuranceLevel: async token => {
        calls.push(['aal', token])
        return {
          data: {
            currentLevel: 'aal2',
            currentAuthenticationMethods: [{ method: 'totp', timestamp: now / 1000 }],
          },
          error: null,
        }
      },
      webauthn: {
        authenticate: async value => {
          calls.push(['webauthn-authenticate', value])
          return { data: { access_token: 'webauthn-aal2-token', refresh_token: 'refresh' }, error: null }
        },
        register: async value => {
          calls.push(['webauthn-register', value])
          return { data: { access_token: 'registered-aal2-token', refresh_token: 'refresh' }, error: null }
        },
      },
      ...overrides,
    },
  }
}

test('lists verified TOTP and WebAuthn factors for account deletion', async () => {
  const client = auth()
  const result = await listDeletionMfaFactors(client)
  assert.deepEqual(result, {
    totp: [{ id: factorId, type: 'totp', label: 'Phone' }],
    webauthn: [],
    unsupported: false,
  })
})

test('TOTP step-up verifies the selected factor and confirms a recent AAL2 token', async () => {
  const client = auth()
  const session = await completeDeletionMfaStepUp(client, factorId, 'totp', '123456', null, now)
  assert.equal(session.access_token, 'aal2-token')
  assert.deepEqual(client.calls, [
    ['challengeAndVerify', { factorId, code: '123456' }],
    ['aal', 'aal2-token'],
  ])
})

test('accounts without verified MFA do not perform a step-up', async () => {
  let challenged = false
  const client = auth({
    listFactors: async () => ({ data: { all: [{ ...factor, status: 'unverified' }] }, error: null }),
    challengeAndVerify: async () => { challenged = true },
  })
  assert.equal(await completeDeletionMfaStepUp(client, '', '', '', null, now), null)
  assert.equal(challenged, false)
})

test('rejects invalid, stale, non-TOTP, and unsupported-factor step-ups', async () => {
  const invalidCode = auth()
  await assert.rejects(
    completeDeletionMfaStepUp(invalidCode, factorId, 'totp', '12', null, now),
    /six-digit/,
  )
  assert.deepEqual(invalidCode.calls, [])

  const stale = auth({
    getAuthenticatorAssuranceLevel: async () => ({
      data: {
        currentLevel: 'aal2',
        currentAuthenticationMethods: [{ method: 'totp', timestamp: now / 1000 - 301 }],
      },
      error: null,
    }),
  })
  await assert.rejects(
    completeDeletionMfaStepUp(stale, factorId, 'totp', '123456', null, now),
    /recent TOTP/,
  )

  const phone = auth({
    listFactors: async () => ({
      data: { all: [{ id: factorId, factor_type: 'phone', status: 'verified' }] },
      error: null,
    }),
  })
  await assert.rejects(
    completeDeletionMfaStepUp(phone, factorId, 'phone', '123456', null, now),
    /Select a verified/,
  )
})

test('WebAuthn deletion step-up uses the registered factor and confirms recent AAL2', async () => {
  const client = auth({
    listFactors: async () => ({ data: { all: [webauthnFactor] }, error: null }),
    getAuthenticatorAssuranceLevel: async token => {
      client.calls.push(['aal', token])
      return {
        data: {
          currentLevel: 'aal2',
          currentAuthenticationMethods: [{ method: 'webauthn', timestamp: now / 1000 }],
        },
        error: null,
      }
    },
  })
  const session = await completeDeletionMfaStepUp(
    client, webauthnFactorId, 'webauthn', '', webauthnConfig, now,
  )
  assert.equal(session.access_token, 'webauthn-aal2-token')
  assert.deepEqual(client.calls, [
    ['webauthn-authenticate', { factorId: webauthnFactorId, webauthn: webauthnConfig }],
    ['aal', 'webauthn-aal2-token'],
  ])
})

test('WebAuthn registration requires valid relying-party configuration and a fresh step-up', async () => {
  const client = auth({
    getAuthenticatorAssuranceLevel: async token => {
      client.calls.push(['aal', token])
      return {
        data: {
          currentLevel: 'aal2',
          currentAuthenticationMethods: [{ method: 'mfa/webauthn', timestamp: now / 1000 }],
        },
        error: null,
      }
    },
  })
  const session = await registerDeletionWebAuthnFactor(
    client, 'Work laptop', webauthnConfig, now,
  )
  assert.equal(session.access_token, 'registered-aal2-token')
  assert.deepEqual(client.calls, [
    ['webauthn-register', { friendlyName: 'Work laptop', webauthn: webauthnConfig }],
    ['aal', 'registered-aal2-token'],
  ])
  await assert.rejects(
    registerDeletionWebAuthnFactor(client, 'Work laptop', {
      rpId: 'other.example', rpOrigins: ['https://falconbroom.com'],
    }, now),
    /origin is not valid/,
  )
})

test('factor-list failures and malformed factor data fail closed', async () => {
  await assert.rejects(
    listDeletionMfaFactors(auth({ listFactors: async () => ({ data: null, error: new Error() }) })),
    /Could not load/,
  )
  await assert.rejects(
    listDeletionMfaFactors(auth({ listFactors: async () => ({
      data: { all: [{ id: factorId, factor_type: 'totp', status: 'unknown' }] },
      error: null,
    }) })),
    /invalid/,
  )
})
