import test from 'node:test'
import assert from 'node:assert/strict'
import {
  enableBrowserWorkflowNotifications,
  notifyWorkflowAttention,
  workflowAttentionEvent,
} from '../src/browserNotifications.mjs'

test('notification permission is requested when opting in to a schedule', async () => {
  const notificationApi = {
    permission: 'default',
    requestPermission: async () => 'granted',
  }
  assert.equal(await enableBrowserWorkflowNotifications(notificationApi), true)
})

test('notification opt-in fails explicitly if permission is denied', async () => {
  await assert.rejects(
    enableBrowserWorkflowNotifications({
      permission: 'denied',
      requestPermission: async () => 'denied',
    }),
    /permission was not granted/,
  )
})

test('only opted-in desktop notification events are mirrored by browser notifications', () => {
  assert.equal(workflowAttentionEvent({ id: 'schedule-a', state: 'active', last_result: { status: 'completed' } }), null)
  const schedule = {
    id: 'schedule-a',
    workflow_name: 'Sensitive workflow name',
    windows_notifications: true,
    state: 'paused',
    last_result: { status: 'failed', at: '2026-01-01T00:00:00Z' },
  }
  assert.match(workflowAttentionEvent(schedule), /attention:paused:failed/)
  assert.equal(workflowAttentionEvent({ ...schedule, windows_notifications: false }), null)
  assert.equal(workflowAttentionEvent({
    ...schedule, state: 'active', last_result: { status: 'failed' },
  }), null)
  const notices = []
  class MockNotification {
    static permission = 'granted'
    constructor(title, options) { notices.push({ title, options }) }
  }
  assert.equal(notifyWorkflowAttention(schedule, MockNotification), true)
  assert.equal(notices[0].title, 'FalconBroom workflow needs review')
  assert.doesNotMatch(JSON.stringify(notices[0]), /Sensitive workflow name/)
})
