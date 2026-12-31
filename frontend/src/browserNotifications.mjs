const STORAGE_PREFIX = 'falconbroom-browser-workflow-notifications-v1:'

function storageKey(accountId) {
  if (typeof accountId !== 'string' || !accountId) return null
  return `${STORAGE_PREFIX}${encodeURIComponent(accountId.toLowerCase())}`
}

export function browserWorkflowNotificationsEnabled(accountId, storage = globalThis.localStorage) {
  const key = storageKey(accountId)
  if (!key) return false
  return storage.getItem(key) === 'enabled'
}

export async function enableBrowserWorkflowNotifications(accountId, notificationApi = globalThis.Notification, storage = globalThis.localStorage) {
  const key = storageKey(accountId)
  if (!key) throw new Error('Sign in before enabling browser notifications.')
  if (!notificationApi || typeof notificationApi.requestPermission !== 'function') {
    throw new Error('This browser does not support notifications.')
  }
  const permission = notificationApi.permission === 'default'
    ? await notificationApi.requestPermission()
    : notificationApi.permission
  if (permission !== 'granted') {
    throw new Error('Browser notification permission was not granted. Check this site’s notification settings and retry.')
  }
  storage.setItem(key, 'enabled')
  return true
}

export function disableBrowserWorkflowNotifications(accountId, storage = globalThis.localStorage) {
  const key = storageKey(accountId)
  if (key) storage.removeItem(key)
}

export function workflowAttentionEvent(schedule) {
  if (!schedule || typeof schedule.id !== 'string') return null
  if (schedule.freshness_alert) {
    return `freshness:${schedule.freshness_alert.at || JSON.stringify(schedule.freshness_alert.issues || [])}`
  }
  const status = schedule.last_result?.status
  const attentionStatuses = new Set([
    'failed', 'blocked', 'interrupted', 'delivery_failed', 'change_report_failed',
    'passphrase_required', 'folder_reauthorization_required', 'relationship_warning',
    'schema_review_required', 'connection_queue_full',
  ])
  if (schedule.folder_pending || schedule.connection_inflight || schedule.connection_dead_letters?.length) {
    return `review:${schedule.folder_pending?.run_id || ''}:${schedule.connection_inflight?.downstream_run_id || ''}:${schedule.connection_dead_letters?.length || 0}`
  }
  if (schedule.state === 'paused' || attentionStatuses.has(status) || schedule.last_relationship_warning) {
    return `attention:${schedule.state}:${status || ''}:${schedule.last_result?.at || ''}`
  }
  return null
}

export function notifyWorkflowAttention(schedule, notificationApi = globalThis.Notification) {
  if (!notificationApi || notificationApi.permission !== 'granted') return false
  const notification = new notificationApi(
    'FalconBroom workflow needs review',
    {
      body: 'A workflow needs attention. Open FalconBroom and review its schedule status.',
      tag: `falconbroom-workflow-${schedule.id}`,
    },
  )
  notification.onclick = () => globalThis.focus?.()
  return true
}
