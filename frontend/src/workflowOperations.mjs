export function workflowOperations(schedules, now = Date.now()) {
  const entries = schedules.map(schedule => {
    const due = Date.parse(schedule.next_due)
    const active = schedule.state === 'active'
    const warnings = Boolean(schedule.freshness_alert || schedule.last_relationship_warning ||
      schedule.last_result?.quality_warnings)
    return {
      schedule,
      due,
      overdue: active && Number.isFinite(due) && due <= now,
      upcoming: active && Number.isFinite(due) && due > now && due <= now + 7 * 86400000,
      attention: schedule.state === 'paused' || Boolean(schedule.folder_pending) || warnings,
      warnings,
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
  }
}
