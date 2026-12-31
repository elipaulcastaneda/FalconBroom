import test from 'node:test'
import assert from 'node:assert/strict'
import {
  browserWorkflowNotificationsEnabled,
  disableBrowserWorkflowNotifications,
  enableBrowserWorkflowNotifications,
  notifyWorkflowAttention,
  workflowAttentionEvent,
} from '../src/browserNotifications.mjs'

function storage() {
  const values = new Map()
  return {
    getItem: key => values.get(key) || null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

test('notification permission is requested on opt-in and preference is account scoped', async () => {
  const preferences = storage()
  const notificationApi = {
    permission: 'default',
    requestPermission: async () => 'granted',
  }
  await enableBrowserWorkflowNotifications('account-a', notificationApi, preferences)
  assert.equal(browserWorkflowNotificationsEnabled('account-a', preferences), true)
  assert.equal(browserWorkflowNotificationsEnabled('account-b', preferences), false)
  disableBrowserWorkflowNotifications('account-a', preferences)
  assert.equal(browserWorkflowNotificationsEnabled('account-a', preferences), false)
})

test('notification opt-in fails explicitly if permission is denied', async () => {
  await assert.rejects(
    enableBrowserWorkflowNotifications('account-a', {
      permission: 'denied',
      requestPermission: async () => 'denied',
    }, storage()),
    /permission was not granted/,
  )
})

test('attention fingerprints track workflow review without exposing its name in the notification', () => {
  assert.equal(workflowAttentionEvent({ id: 'schedule-a', state: 'active', last_result: { status: 'completed' } }), null)
  const schedule = {
    id: 'schedule-a',
    workflow_name: 'Sensitive workflow name',
    state: 'paused',
    last_result: { status: 'failed', at: '2026-01-01T00:00:00Z' },
  }
  assert.match(workflowAttentionEvent(schedule), /attention:paused:failed/)
  const notices = []
  class MockNotification {
    static permission = 'granted'
    constructor(title, options) { notices.push({ title, options }) }
  }
  assert.equal(notifyWorkflowAttention(schedule, MockNotification), true)
  assert.equal(notices[0].title, 'FalconBroom workflow needs review')
  assert.doesNotMatch(JSON.stringify(notices[0]), /Sensitive workflow name/)
})
