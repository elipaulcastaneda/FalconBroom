import test from 'node:test'
import assert from 'node:assert/strict'
import { compareWorkflowConfiguration, groupWorkflowVersions, workflowHistoryTarget, workflowRunProgress } from '../src/workflowPresentation.mjs'

test('groups versions by family, including archived only when requested', () => {
  const versions = [
    { id: 'a1', family_id: 'a', name: 'Orders', version: 1, status: 'approved' },
    { id: 'b1', family_id: 'b', name: 'Orders', version: 1, status: 'approved' },
    { id: 'a3', family_id: 'a', name: 'Orders revised', version: 3, status: 'draft' },
    { id: 'a2', family_id: 'a', name: 'Orders', version: 2, status: 'archived' },
  ]
  const visible = groupWorkflowVersions(versions)
  assert.deepEqual(visible.map(group => group.versions.map(item => item.id)), [['a3', 'a1'], ['b1']])
  assert.deepEqual(groupWorkflowVersions(versions, true)[0].versions.map(item => item.id), ['a3', 'a2', 'a1'])
  assert.deepEqual(versions.map(item => item.id), ['a1', 'b1', 'a3', 'a2'])
})

test('comparison detects actual settings and ordered steps without treating object order or absent optional fields as changes', () => {
  const base = { expected_columns: ['id'], steps: [{ action: 'rename', params: { new_name: 'ID', extra: false } }] }
  const draft = { expected_columns: ['id'], steps: [{ params: { extra: false, new_name: 'ID' }, action: 'rename' }], quality_rules: [] }
  assert.deepEqual(compareWorkflowConfiguration(base, draft).filter(item => item.changed), [])
  draft.steps.push({ action: 'normalize', column: 'ID', params: { case: 'trim' } })
  draft.quality_rules = [{ type: 'unique', column: 'ID' }]
  const changes = compareWorkflowConfiguration(base, draft).filter(item => item.changed)
  assert.deepEqual(changes.map(item => item.label), ['Main input steps', 'Main quality rules'])
  assert.equal(changes[0].before.length, 1)
  assert.equal(changes[0].after.length, 2)
})

test('progress identifies prerequisite, review, block and completed states', () => {
  const ready = {
    workflow: { status: 'approved' }, uploaded: true, columnsLoaded: true, mappingComplete: true,
    joinsReady: true, editingJoins: false, pendingInputWorkflows: false, review: null,
    acceptFailures: false, completed: false,
  }
  assert.equal(workflowRunProgress({ ...ready, workflow: null }).step, 1)
  assert.match(workflowRunProgress({ ...ready, workflow: { status: 'draft' } }).action, /approve/)
  assert.match(workflowRunProgress({ ...ready, workflow: { status: 'archived' } }).action, /Restore/)
  assert.match(workflowRunProgress({ ...ready, uploaded: false }).action, /upload/)
  assert.match(workflowRunProgress({ ...ready, uploaded: false, fileChosen: true }).action, /Upload and match/)
  assert.match(workflowRunProgress({ ...ready, columnsLoaded: false }).action, /worksheet/)
  assert.match(workflowRunProgress({ ...ready, mappingComplete: false }).action, /Match/)
  assert.match(workflowRunProgress({ ...ready, joinsReady: false }).action, /join input/)
  assert.match(workflowRunProgress({ ...ready, editingJoins: true }).action, /join edits/)
  assert.match(workflowRunProgress({ ...ready, pendingInputWorkflows: true }).action, /approve/)
  assert.match(workflowRunProgress(ready).action, /Validate and review/)
  assert.equal(workflowRunProgress({ ...ready, review: { quality_blocked: true } }).step, 3)
  assert.match(workflowRunProgress({ ...ready, review: { quality_blocked: true } }).action, /blocking/)
  assert.match(workflowRunProgress({ ...ready, review: { quality_blocked: true }, acceptFailures: true }).action, /confirm/)
  assert.equal(workflowRunProgress({ ...ready, completed: true }).step, 4)
})

test('schedule history links target an available related run or the history section', () => {
  const history = [{ id: 'run-1' }]
  assert.deepEqual(workflowHistoryTarget(history, 'run-1'), {
    href: '#workflow-history-run-run-1', label: 'View related run in history',
  })
  assert.deepEqual(workflowHistoryTarget(history, 'missing'), {
    href: '#workflow-history', label: 'View workflow run history',
  })
  assert.deepEqual(workflowHistoryTarget([], null), {
    href: '#workflow-history', label: 'View workflow run history',
  })
})
