import test from 'node:test'
import assert from 'node:assert/strict'
import { browserWorkflowStorageKey } from '../src/workflowStorageKeys.mjs'

test('browser workflow storage keys are isolated by authenticated account', () => {
  assert.notEqual(
    browserWorkflowStorageKey('checkpoints', 'account-a'),
    browserWorkflowStorageKey('checkpoints', 'account-b'),
  )
  assert.equal(
    browserWorkflowStorageKey('history', 'ACCOUNT-A'),
    browserWorkflowStorageKey('history', 'account-a'),
  )
})

test('browser workflow storage keys are unavailable without a valid owner and kind', () => {
  assert.equal(browserWorkflowStorageKey('history', null), null)
  assert.equal(browserWorkflowStorageKey('unknown', 'account-a'), null)
})
