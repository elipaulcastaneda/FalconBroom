const REVIEW_RESULTS = new Set([
  'storage_review_required',
  'shared_data_review_required',
  'storage_writes_pending',
  'billing_review_required',
])
const STORAGE_BUCKET = 'falconbroom-account-data'

export async function processDeletionJob(deps) {
  const job = await deps.claim()
  if (job === null) return { status: 'idle' }
  if (!job || typeof job.job_id !== 'string' || typeof job.user_id !== 'string' ||
      typeof job.lease_id !== 'string' || typeof job.database_deleted !== 'boolean') {
    throw new Error('Invalid deletion job')
  }

  try {
    if (!job.database_deleted) {
      const storage = await deps.deleteStorageObjects(job.job_id, job.lease_id, job.user_id)
      if (REVIEW_RESULTS.has(storage)) {
        return { status: 'needs_review', job_id: job.job_id }
      }
      if (storage !== 'completed') throw new Error('Invalid Storage deletion result')
      const result = await deps.deleteDatabase(job.job_id, job.lease_id)
      if (REVIEW_RESULTS.has(result)) {
        return { status: 'needs_review', job_id: job.job_id }
      }
      if (result !== 'completed') throw new Error('Invalid database deletion result')
    }

    const billing = await deps.clearTerminalBillingRecords(job.job_id, job.lease_id)
    if (REVIEW_RESULTS.has(billing)) {
      return { status: 'needs_review', job_id: job.job_id }
    }
    if (billing !== 'completed') throw new Error('Invalid billing cleanup result')

    const ready = await deps.beforeAuth(job.job_id, job.lease_id)
    if (REVIEW_RESULTS.has(ready)) {
      return { status: 'needs_review', job_id: job.job_id }
    }
    if (ready !== 'ready_for_auth') throw new Error('Invalid pre-Auth result')

    if (!await deps.renewLease(job.job_id, job.lease_id)) {
      throw new Error('Deletion job lease lost before Auth deletion')
    }
    await deps.deleteAuthUser(job.user_id)

    if (!await deps.finishCompleted(job.job_id, job.lease_id)) {
      throw new Error('Deletion job could not be finalized')
    }
    return { status: 'completed', job_id: job.job_id }
  } catch {
    deps.logError('Deletion worker failed')
    if (!await deps.finishRetry(job.job_id, job.lease_id)) {
      deps.logError('Deletion job lease lost or already completed; retry will use the current job state')
    }
    return { status: 'retry', job_id: job.job_id }
  }
}

function isMissingAuthUser(error) {
  return error?.status === 404 || error?.code === 'user_not_found'
}

export function deletionWorkerDependencies(
  admin, logError, { enableClaim = false, storageBucket = STORAGE_BUCKET } = {},
) {
  async function rpc(name, args) {
    const { data, error } = await admin.rpc(name, args)
    if (error) throw new Error(`Deletion RPC ${name} failed`)
    return data
  }

  async function finish(jobId, leaseId, result) {
    const data = await rpc('falconbroom_finish_deletion_job', {
      p_job_id: jobId, p_lease_id: leaseId, p_result: result,
    })
    if (typeof data !== 'boolean') throw new Error('Invalid deletion job result')
    return data
  }

  return {
    async purgeCompletedJobs() {
      const data = await rpc('falconbroom_purge_completed_deletion_jobs', {})
      if (!Number.isSafeInteger(data) || data < 0) {
        throw new Error('Invalid deletion retention result')
      }
      return data
    },
    claim: () => {
      if (!enableClaim) {
        throw new Error('Deletion worker disabled: account deletion is not enabled')
      }
      return rpc('falconbroom_claim_deletion_job', {})
    },
    deleteDatabase: (jobId, leaseId) => rpc('falconbroom_deletion_database_step', {
      p_job_id: jobId, p_lease_id: leaseId,
    }),
    clearTerminalBillingRecords: (jobId, leaseId) =>
      rpc('falconbroom_clear_terminal_billing_records', {
        p_job_id: jobId, p_lease_id: leaseId,
      }),
    async deleteStorageObjects(jobId, leaseId, userId) {
      const result = await rpc('falconbroom_list_deletion_storage_objects', {
        p_job_id: jobId, p_lease_id: leaseId,
      })
      if (!result || typeof result.status !== 'string') {
        throw new Error('Invalid managed Storage inventory result')
      }
      if (REVIEW_RESULTS.has(result.status)) return result.status
      if (result.status !== 'ready' || !Array.isArray(result.objects)) {
        throw new Error('Invalid managed Storage inventory result')
      }
      for (const object of result.objects) {
        if (!object || object.bucket_id !== storageBucket ||
            typeof object.object_name !== 'string' ||
            !object.object_name.startsWith(`${userId}/`) ||
            object.object_name.length > 512) {
          throw new Error('Invalid managed Storage object record')
        }
        const { error } = await admin.storage.from(storageBucket).remove([object.object_name])
        if (error) throw new Error('Managed Storage object deletion failed')
        const removed = await rpc('falconbroom_forget_deletion_storage_object', {
          p_job_id: jobId, p_lease_id: leaseId,
          p_bucket_id: storageBucket, p_object_name: object.object_name,
        })
        if (typeof removed !== 'boolean' || !removed) {
          throw new Error('Managed Storage object could not be finalized')
        }
      }
      return 'completed'
    },
    async beforeAuth(jobId, leaseId) {
      const billing = await rpc('falconbroom_billing_deletion_before_auth', {
        p_job_id: jobId, p_lease_id: leaseId,
      })
      if (billing !== 'ready_for_auth') return billing
      return rpc('falconbroom_deletion_before_auth', {
        p_job_id: jobId, p_lease_id: leaseId,
      })
    },
    renewLease: async (jobId, leaseId) => {
      const data = await rpc('falconbroom_renew_deletion_job', {
        p_job_id: jobId, p_lease_id: leaseId,
      })
      if (typeof data !== 'boolean') throw new Error('Invalid deletion lease result')
      return data
    },
    async deleteAuthUser(userId) {
      const { data, error } = await admin.auth.admin.getUserById(userId)
      if (error && !isMissingAuthUser(error)) {
        throw new Error('Auth account lookup failed')
      }
      if (!data?.user || isMissingAuthUser(error)) return

      const { error: deleteError } = await admin.auth.admin.deleteUser(userId)
      if (!deleteError) return
      if (isMissingAuthUser(deleteError)) return

      const { data: after, error: lookupError } = await admin.auth.admin.getUserById(userId)
      if ((!after?.user && isMissingAuthUser(lookupError)) || !after?.user && !lookupError) return
      throw new Error('Auth account deletion failed')
    },
    finishCompleted: (jobId, leaseId) => finish(jobId, leaseId, 'completed'),
    finishRetry: (jobId, leaseId) => finish(jobId, leaseId, 'retry'),
    logError,
  }
}
