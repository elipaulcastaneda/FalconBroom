import test from 'node:test'
import assert from 'node:assert/strict'
import { shouldNotifyWorkflow } from '../src/workflowNotifications.mjs'

test('only opted-in attention events produce a Windows notification', () => {
  assert.equal(shouldNotifyWorkflow({ schedule: { state: 'paused' } }), false)
  const schedule = { windows_notifications: true, state: 'active', last_result: { status: 'completed' } }
  assert.equal(shouldNotifyWorkflow({ schedule, freshness_event: 'warning' }), true)
  assert.equal(shouldNotifyWorkflow({ schedule, freshness_event: 'resolved' }), false)
  assert.equal(shouldNotifyWorkflow({ schedule }), false)
  assert.equal(shouldNotifyWorkflow({ schedule: { ...schedule, state: 'paused' } }), true)
  assert.equal(shouldNotifyWorkflow({ schedule: { ...schedule, last_result: { status: 'relationship_warning' } } }), true)
  assert.equal(shouldNotifyWorkflow({ schedule: { ...schedule, last_result: { status: 'no_changes' } } }), false)
})
