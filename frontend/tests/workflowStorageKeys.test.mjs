import test from 'node:test'
import assert from 'node:assert/strict'
import { browserWorkflowStorageKey } from '../src/workflowStorageKeys.mjs'

test('browser workflow storage keys are account-specific', () => {
  const accountA = browserWorkflowStorageKey('history', 'USER-A')
  const accountB = browserWorkflowStorageKey('history', 'user-b')

  assert.equal(accountA, 'falconbroom:account:user-a:upload-history')
  assert.notEqual(accountA, accountB)
})

test('unknown accounts and workflow data kinds do not produce shared keys', () => {
  assert.equal(browserWorkflowStorageKey('drafts', null), null)
  assert.equal(browserWorkflowStorageKey('other', 'user-a'), null)
})