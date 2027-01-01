export async function enableBrowserWorkflowNotifications(notificationApi = globalThis.Notification) {
  if (!notificationApi || typeof notificationApi.requestPermission !== 'function') {
    throw new Error('This browser does not support notifications.')
  }
  const permission = notificationApi.permission === 'default'
    ? await notificationApi.requestPermission()
    : notificationApi.permission
  if (permission !== 'granted') {
    throw new Error('Browser notification permission was not granted. Check this site’s notification settings and retry.')
  }
  return true
}

export function workflowAttentionEvent(schedule) {
  if (!schedule || typeof schedule.id !== 'string' || schedule.windows_notifications !== true) return null
  if (schedule.freshness_alert) {
    return `freshness:${schedule.freshness_alert.at || JSON.stringify(schedule.freshness_alert.issues || [])}`
  }
  const status = schedule.last_result?.status
  if (schedule.state === 'paused' || status === 'relationship_warning') {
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
