export function workflowOperations(schedules, now = Date.now()) {
  const entries = schedules.map(schedule => {
    const due = Date.parse(schedule.next_due)
    const active = schedule.state === 'active'
    const pending = schedule.connection_backlog?.pending || 0
    const deadLetters = schedule.connection_backlog?.dead_letters || 0
    const outboxPending = schedule.connection_backlog?.outbox_pending || 0
    const warnings = Boolean(schedule.freshness_alert || schedule.last_relationship_warning ||
      schedule.last_result?.quality_warnings)
    const connectedWork = pending > 0 || deadLetters > 0 || outboxPending > 0
    return {
      schedule,
      due,
      overdue: active && Number.isFinite(due) && due <= now,
      upcoming: active && Number.isFinite(due) && due > now && due <= now + 7 * 86400000,
      attention: schedule.state === 'paused' || Boolean(schedule.folder_pending) || warnings || connectedWork,
      warnings,
      pending,
      deadLetters,
      outboxPending,
      oldestBacklogAgeSeconds: schedule.connection_backlog?.oldest_age_seconds ?? null,
    }
  })
  entries.sort((a, b) => Number(b.attention) - Number(a.attention) ||
    Number(b.overdue) - Number(a.overdue) ||
    (Number.isFinite(a.due) ? a.due : Infinity) - (Number.isFinite(b.due) ? b.due : Infinity) ||
    a.schedule.id.localeCompare(b.schedule.id))
  return {
    entries,
    due: entries.filter(item => item.overdue).length,
    upcoming: entries.filter(item => item.upcoming).length,
    attention: entries.filter(item => item.attention).length,
    paused: entries.filter(item => item.schedule.state === 'paused').length,
    pending: entries.reduce((total, item) => total + item.pending, 0),
    deadLetters: entries.reduce((total, item) => total + item.deadLetters, 0),
    outboxPending: entries.reduce((total, item) => total + item.outboxPending, 0),
    longestBacklogAgeSeconds: entries.reduce((longest, item) =>
      item.oldestBacklogAgeSeconds == null ? longest : Math.max(longest, item.oldestBacklogAgeSeconds), 0),
    successful: entries.filter(item => item.schedule.last_success_at).length,
  }
}
