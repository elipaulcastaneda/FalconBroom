import test from 'node:test'
import assert from 'node:assert/strict'
import { createPasswordRecoveryTracker, isPasswordRecoveryCallback } from '../src/authRecovery.mjs'

test('recognizes Supabase recovery type in the URL hash or query', () => {
  assert.equal(isPasswordRecoveryCallback({ search: '', hash: '#access_token=token&type=recovery' }), true)
  assert.equal(isPasswordRecoveryCallback({ search: '?type=recovery&code=code', hash: '' }), true)
})

test('does not treat other auth callbacks as password recovery', () => {
  assert.equal(isPasswordRecoveryCallback({ search: '?type=signup', hash: '' }), false)
  assert.equal(isPasswordRecoveryCallback({ search: '', hash: '#access_token=token&type=signup' }), false)
})

test('retains a recovery event received before the app subscribes', () => {
  const tracker = createPasswordRecoveryTracker()
  tracker.activate()

  let notified = false
  tracker.subscribe(() => { notified = true })

  assert.equal(tracker.active, true)
  assert.equal(notified, true)
})
