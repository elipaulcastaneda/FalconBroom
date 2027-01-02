import test from 'node:test'
import assert from 'node:assert/strict'
import { deletionWorkerDependencies, processDeletionJob } from './worker.mjs'

function fake(overrides = {}) {
  const calls = []
  return {
    calls,
    claim: async () => ({
      job_id: 'job', user_id: 'user', lease_id: 'lease', database_deleted: false,
    }),
    deleteStorageObjects: async (...args) => {
      calls.push(['storage', ...args])
      return 'completed'
    },
    deleteDatabase: async (...args) => { calls.push(['database', ...args]); return 'completed' },
    clearTerminalBillingRecords: async (...args) => {
      calls.push(['clear-billing', ...args])
      return 'completed'
    },
    beforeAuth: async (...args) => { calls.push(['before-auth', ...args]); return 'ready_for_auth' },
    renewLease: async (...args) => { calls.push(['renew', ...args]); return true },
    deleteAuthUser: async (...args) => { calls.push(['auth', ...args]) },
    finishCompleted: async (...args) => { calls.push(['complete', ...args]); return true },
    finishRetry: async (...args) => { calls.push(['retry', ...args]); return true },
    logError: (...args) => calls.push(['error', ...args]),
    ...overrides,
  }
}

test('database cleanup and review precede Auth deletion and final job completion', async () => {
  const deps = fake()
  assert.deepEqual(await processDeletionJob(deps), { status: 'completed', job_id: 'job' })
  assert.deepEqual(deps.calls, [
    ['storage', 'job', 'lease', 'user'],
    ['database', 'job', 'lease'],
    ['clear-billing', 'job', 'lease'],
    ['before-auth', 'job', 'lease'],
    ['renew', 'job', 'lease'],
    ['auth', 'user'],
    ['complete', 'job', 'lease'],
  ])
})

test('a database step already committed is resumed at the pre-Auth check', async () => {
  const deps = fake({ claim: async () => ({
    job_id: 'job', user_id: 'user', lease_id: 'lease', database_deleted: true,
  }) })
  assert.deepEqual(await processDeletionJob(deps), { status: 'completed', job_id: 'job' })
  assert.deepEqual(deps.calls, [
    ['clear-billing', 'job', 'lease'],
    ['before-auth', 'job', 'lease'],
    ['renew', 'job', 'lease'],
    ['auth', 'user'],
    ['complete', 'job', 'lease'],
  ])
})

test('shared or Storage data pauses before Auth deletion', async () => {
  for (const result of ['storage_review_required', 'shared_data_review_required']) {
    const database = fake({ deleteDatabase: async (...args) => {
      database.calls.push(['database', ...args])
      return result
    } })
    assert.deepEqual(await processDeletionJob(database), { status: 'needs_review', job_id: 'job' })
    assert.deepEqual(database.calls, [
      ['storage', 'job', 'lease', 'user'],
      ['database', 'job', 'lease'],
    ])

    const preAuth = fake({ beforeAuth: async (...args) => {
      preAuth.calls.push(['before-auth', ...args])
      return result
    } })
    assert.deepEqual(await processDeletionJob(preAuth), { status: 'needs_review', job_id: 'job' })
    assert.deepEqual(preAuth.calls, [
      ['storage', 'job', 'lease', 'user'],
      ['database', 'job', 'lease'], ['clear-billing', 'job', 'lease'],
      ['before-auth', 'job', 'lease'],
    ])
  }
})

test('billing review pauses after database cleanup and before Auth deletion', async () => {
  const deps = fake({
    clearTerminalBillingRecords: async (...args) => {
      deps.calls.push(['clear-billing', ...args])
      return 'billing_review_required'
    },
  })
  assert.deepEqual(await processDeletionJob(deps), { status: 'needs_review', job_id: 'job' })
  assert.ok(deps.calls.some(call => call[0] === 'clear-billing'))
  assert.ok(!deps.calls.some(call => call[0] === 'before-auth' || call[0] === 'auth'))

  const finalCheck = fake({
    beforeAuth: async (...args) => {
      finalCheck.calls.push(['before-auth', ...args])
      return 'billing_review_required'
    },
  })
  assert.deepEqual(await processDeletionJob(finalCheck), { status: 'needs_review', job_id: 'job' })
  assert.ok(!finalCheck.calls.some(call => call[0] === 'auth'))
})

test('failures retry without claiming Auth or exposing provider details', async () => {
  for (const overrides of [
    { deleteDatabase: async () => { throw new Error('private detail') } },
    { deleteDatabase: async () => 'unexpected' },
    { beforeAuth: async () => 'unexpected' },
    { renewLease: async () => false },
    { deleteAuthUser: async () => { throw new Error('private detail') } },
    { finishCompleted: async () => false },
  ]) {
    const deps = fake(overrides)
    assert.deepEqual(await processDeletionJob(deps), { status: 'retry', job_id: 'job' })
    assert.ok(deps.calls.some(call => call[0] === 'retry'))
    assert.ok(!deps.calls.some(call => call[0] === 'complete'))
    assert.deepEqual(deps.calls.filter(call => call[0] === 'error'), [
      ['error', 'Deletion worker failed'],
    ])
  }
})

test('a lost lease while recording retry is surfaced for lease expiry recovery', async () => {
  const deps = fake({
    deleteAuthUser: async () => { throw new Error('temporary failure') },
    finishRetry: async (...args) => { deps.calls.push(['retry', ...args]); return false },
  })
  assert.deepEqual(await processDeletionJob(deps), { status: 'retry', job_id: 'job' })
  assert.ok(deps.calls.some(call => call[0] === 'error' && call[1].includes('lease lost')))
})

test('an empty queue makes no changes', async () => {
  const deps = fake({ claim: async () => null })
  assert.deepEqual(await processDeletionJob(deps), { status: 'idle' })
  assert.deepEqual(deps.calls, [])
})

test('real worker dependencies cannot claim a job before explicit enablement', async () => {
  let rpcCalled = false
  const deps = deletionWorkerDependencies({
    rpc: async () => { rpcCalled = true; throw new Error('unexpected RPC') },
  }, () => {})
  await assert.rejects(processDeletionJob(deps), /not enabled/)
  assert.equal(rpcCalled, false)
})

test('enabled worker uses Auth Admin API after the database checks', async () => {
  const calls = []
  const admin = {
    rpc: async (name, args) => {
      calls.push([name, args])
      if (name === 'falconbroom_claim_deletion_job') {
        return { data: { job_id: 'job', user_id: 'user', lease_id: 'lease', database_deleted: false }, error: null }
      }
      if (name === 'falconbroom_list_deletion_storage_objects') {
        return { data: { status: 'ready', objects: [] }, error: null }
      }
      if (name === 'falconbroom_deletion_database_step') return { data: 'completed', error: null }
      if (name === 'falconbroom_clear_terminal_billing_records') return { data: 'completed', error: null }
      if (name === 'falconbroom_billing_deletion_before_auth') return { data: 'ready_for_auth', error: null }
      if (name === 'falconbroom_deletion_before_auth') return { data: 'ready_for_auth', error: null }
      if (name === 'falconbroom_renew_deletion_job') return { data: true, error: null }
      if (name === 'falconbroom_finish_deletion_job') return { data: true, error: null }
      return { data: null, error: { message: 'unexpected RPC' } }
    },
    auth: { admin: {
      getUserById: async id => { calls.push(['get-user', id]); return { data: { user: { id } }, error: null } },
      deleteUser: async id => { calls.push(['delete-user', id]); return { error: null } },
    } },
  }
  const deps = deletionWorkerDependencies(admin, () => {}, { enableClaim: true })
  assert.deepEqual(await processDeletionJob(deps), { status: 'completed', job_id: 'job' })
  const beforeAuth = calls.findIndex(call => call[0] === 'falconbroom_deletion_before_auth')
  const storageList = calls.findIndex(call => call[0] === 'falconbroom_list_deletion_storage_objects')
  const database = calls.findIndex(call => call[0] === 'falconbroom_deletion_database_step')
  const clearBilling = calls.findIndex(call => call[0] === 'falconbroom_clear_terminal_billing_records')
  const billingPreAuth = calls.findIndex(call => call[0] === 'falconbroom_billing_deletion_before_auth')
  const authDelete = calls.findIndex(call => call[0] === 'delete-user')
  const complete = calls.findIndex(call =>
    call[0] === 'falconbroom_finish_deletion_job' && call[1].p_result === 'completed')
  assert.ok(
    storageList < database && database < clearBilling && clearBilling < billingPreAuth &&
    billingPreAuth < beforeAuth && beforeAuth < authDelete && authDelete < complete,
  )
})

test('registered Storage objects are removed through the Storage API before database cleanup', async () => {
  const calls = []
  const admin = {
    rpc: async (name, args) => {
      calls.push([name, args])
      if (name === 'falconbroom_list_deletion_storage_objects') {
        return {
          data: {
            status: 'ready',
            objects: [{ bucket_id: 'falconbroom-account-data', object_name: 'user/uploads/file.csv' }],
          },
          error: null,
        }
      }
      if (name === 'falconbroom_forget_deletion_storage_object') return { data: true, error: null }
      return { data: null, error: null }
    },
    storage: {
      from: bucket => ({
        remove: async names => {
          calls.push(['remove', bucket, names])
          return { data: [], error: null }
        },
      }),
    },
  }
  const deps = deletionWorkerDependencies(admin, () => {})
  assert.equal(await deps.deleteStorageObjects('job', 'lease', 'user'), 'completed')
  assert.deepEqual(calls, [
    ['falconbroom_list_deletion_storage_objects', { p_job_id: 'job', p_lease_id: 'lease' }],
    ['remove', 'falconbroom-account-data', ['user/uploads/file.csv']],
    ['falconbroom_forget_deletion_storage_object', {
      p_job_id: 'job',
      p_lease_id: 'lease',
      p_bucket_id: 'falconbroom-account-data',
      p_object_name: 'user/uploads/file.csv',
    }],
  ])
})

test('Auth already absent is idempotently finalized', async () => {
  const admin = {
    auth: { admin: {
      getUserById: async () => ({ data: { user: null }, error: { status: 404, code: 'user_not_found' } }),
      deleteUser: async () => { assert.fail('must not delete a missing user') },
    } },
  }
  const deps = deletionWorkerDependencies(admin, () => {})
  await deps.deleteAuthUser('user')
})
