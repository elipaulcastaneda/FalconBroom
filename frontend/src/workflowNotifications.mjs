export function shouldNotifyWorkflow(result) {
  const schedule = result?.schedule
  if (!schedule?.windows_notifications) return false
  if (result.freshness_event) return result.freshness_event === 'warning'
  return schedule.state === 'paused' || schedule.last_result?.status === 'relationship_warning'
}
