import { handleDeletionPreflight, supabaseDependencies } from './core.mjs'
import { deletionJobDependencies, handleDeletionJobRequest } from './jobs.mjs'
import { deletionWorkerDependencies } from './worker.mjs'
import {
  handleDeletionLocalCompleteRequest,
  handleDeletionWorkerRequest,
} from './worker-http.mjs'

export function deletionRouter({
  config, enableAccountDeletion, expectedProjectUrl, storageMode, storageBucket, workerSecret, createClient, logError,
}) {
  const storageConfigured = storageMode === 'permanently_disabled'
    || (storageMode === 'managed' && storageBucket === 'falconbroom-account-data')
  const enabled = enableAccountDeletion === '1'
    && typeof expectedProjectUrl === 'string'
    && config.url === expectedProjectUrl
    && storageConfigured
    && typeof workerSecret === 'string'
    && workerSecret.length >= 32 && workerSecret.length <= 512
  const authDeps = supabaseDependencies(createClient, config.url, config.anonKey, config.serviceKey, logError)
  let jobs
  let worker
  if (enabled) {
    const admin = createClient(config.url, config.serviceKey, {
      auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
    })
    jobs = deletionJobDependencies(authDeps, admin)
    worker = deletionWorkerDependencies(admin, logError, {
      enableClaim: true,
      storageBucket: storageBucket || 'falconbroom-account-data',
    })
  }

  return request => {
    const pathname = new URL(request.url).pathname
    if (pathname.endsWith('/worker/local-complete')) {
      return handleDeletionLocalCompleteRequest(
        request,
        { enabled, secret: workerSecret, jobs, logError },
      )
    }
    if (pathname.endsWith('/worker')) {
      return handleDeletionWorkerRequest(
        request,
        { enabled, secret: workerSecret, worker, logError },
      )
    }
    return enabled
      ? handleDeletionJobRequest(request, jobs)
      : handleDeletionPreflight(request, authDeps)
  }
}
