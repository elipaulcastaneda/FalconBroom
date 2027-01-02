import { createClient } from 'npm:@supabase/supabase-js@2.112.4'
import { supabaseConfig } from '../delete-account/core.mjs'
import { handleManagedStorageWrite } from './write.mjs'

const BUCKET = 'falconbroom-account-data'

function allowedOrigins(raw: string | undefined): Set<string> {
  if (!raw) return new Set()
  const values = raw.split(',').map(value => value.trim()).filter(Boolean)
  const origins = new Set<string>()
  for (const value of values) {
    const url = new URL(value)
    if (url.origin !== value ||
        (url.protocol !== 'https:' &&
          !(url.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(url.hostname)))) {
      throw new Error('Invalid managed Storage origin')
    }
    origins.add(url.origin)
  }
  return origins
}

Deno.serve(async (request: Request) => {
  let config: ReturnType<typeof supabaseConfig>
  let origins: Set<string>
  try {
    config = supabaseConfig({
      SUPABASE_URL: Deno.env.get('SUPABASE_URL'),
      SUPABASE_PUBLISHABLE_KEYS: Deno.env.get('SUPABASE_PUBLISHABLE_KEYS'),
      SUPABASE_SECRET_KEYS: Deno.env.get('SUPABASE_SECRET_KEYS'),
      SUPABASE_ANON_KEY: Deno.env.get('SUPABASE_ANON_KEY'),
      SUPABASE_SERVICE_ROLE_KEY: Deno.env.get('SUPABASE_SERVICE_ROLE_KEY'),
    })
    origins = allowedOrigins(Deno.env.get('FALCONBROOM_ACCOUNT_STORAGE_ALLOWED_ORIGINS'))
  } catch {
    console.error('Managed Storage is not configured')
    return Response.json({ error: 'Managed Storage is unavailable' }, {
      status: 503,
      headers: { 'Cache-Control': 'no-store' },
    })
  }

  const enabled = Deno.env.get('FALCONBROOM_ACCOUNT_STORAGE_ENABLED') === '1'
    && Deno.env.get('FALCONBROOM_ACCOUNT_STORAGE_BUCKET') === BUCKET
    && origins.size > 0
  const auth = createClient(config.url, config.anonKey, {
    auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  })
  const admin = createClient(config.url, config.serviceKey, {
    auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  })
  async function rpc(name: string, args: Record<string, unknown>) {
    const { data, error } = await admin.rpc(name, args)
    if (error) throw new Error(`Managed Storage RPC ${name} failed`)
    return data
  }

  return handleManagedStorageWrite(request, {
    enabled,
    bucket: Deno.env.get('FALCONBROOM_ACCOUNT_STORAGE_BUCKET'),
    allowedOrigins: origins,
    async getUser(token: string) {
      const { data, error } = await auth.auth.getUser(token)
      if (error) {
        if (error.status === 401 || error.status === 403) return null
        throw new Error('Managed Storage identity lookup failed')
      }
      return data.user
    },
    beginWrite: async (userId: string, bucket: string, objectName: string) =>
      rpc('falconbroom_begin_account_storage_write', {
        p_user_id: userId, p_bucket_id: bucket, p_object_name: objectName,
      }),
    async uploadObject(bucket: string, objectName: string, bytes: Uint8Array, contentType: string) {
      const { error } = await admin.storage.from(bucket).upload(
        objectName, new Blob([bytes]), { contentType, upsert: false },
      )
      if (error) throw new Error('Managed Storage upload failed')
    },
    finishWrite: async (userId: string, leaseId: string) =>
      rpc('falconbroom_finish_account_storage_write', {
        p_user_id: userId, p_lease_id: leaseId,
      }),
    abortWrite: async (userId: string, leaseId: string) =>
      rpc('falconbroom_abort_account_storage_write', {
        p_user_id: userId, p_lease_id: leaseId,
      }),
    logError: message => console.error(message),
  })
})
