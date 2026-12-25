import test from 'node:test'
import assert from 'node:assert/strict'
import { workflowOperations } from '../src/workflowOperations.mjs'

test('overview prioritizes actionable schedules and counts actual due checks', () => {
  const now = Date.parse('2026-01-01T12:00:00Z')
  const schedules = [
    { id: 'later', state: 'active', next_due: '2026-01-04T12:00:00Z' },
    { id: 'due', state: 'active', next_due: '2026-01-01T11:00:00Z' },
    { id: 'paused', state: 'paused', next_due: '2025-12-01T12:00:00Z' },
    { id: 'warning', state: 'active', next_due: '2026-01-20T12:00:00Z', last_result: { quality_warnings: 1 } },
  ]
  const result = workflowOperations(schedules, now)
  assert.equal(result.due, 1)
  assert.equal(result.upcoming, 1)
  assert.equal(result.paused, 1)
  assert.equal(result.attention, 2)
  assert.deepEqual(result.entries.map(item => item.schedule.id), ['paused', 'warning', 'due', 'later'])
  assert.equal(schedules[0].id, 'later')
})

test('freshness, relationship and unresolved inputs require attention', () => {
  const result = workflowOperations([
    { id: 'freshness', state: 'active', next_due: '2026-01-01T00:00:00Z', freshness_alert: {} },
    { id: 'relationship', state: 'active', next_due: '2026-01-02T00:00:00Z', last_relationship_warning: {} },
    { id: 'pending', state: 'paused', next_due: '2026-01-03T00:00:00Z', folder_pending: {} },
  ], Date.parse('2026-01-01T00:00:00Z'))
  assert.equal(result.attention, 3)
  assert.equal(result.due, 1)
  assert.equal(result.entries.filter(item => item.warnings).length, 2)
})

test('overview includes connected backlog, dead letters, outbox recovery and success totals', () => {
  const result = workflowOperations([
    { id: 'queued', state: 'active', next_due: '2026-02-01T00:00:00Z', last_success_at: '2026-01-01T00:00:00Z',
      connection_backlog: { pending: 2, dead_letters: 1, outbox_pending: 1, oldest_age_seconds: 900 } },
    { id: 'clear', state: 'active', next_due: '2026-02-01T00:00:00Z' },
  ], Date.parse('2026-01-01T00:00:00Z'))
  assert.equal(result.attention, 1)
  assert.equal(result.pending, 2)
  assert.equal(result.deadLetters, 1)
  assert.equal(result.outboxPending, 1)
  assert.equal(result.longestBacklogAgeSeconds, 900)
  assert.equal(result.successful, 1)
})
