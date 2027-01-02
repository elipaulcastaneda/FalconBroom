import { createClient } from '@supabase/supabase-js'
import { credentialStorage, isDesktop } from './credentialStorage'
import { createPasswordRecoveryTracker, isPasswordRecoveryCallback } from './authRecovery.mjs'

// Secrets pasted into CI often carry stray quotes, spaces or newlines.
const clean = (v) => String(v || '').trim().replace(/^["']|["']$/g, '').trim()
const SUPABASE_URL = clean(import.meta.env.VITE_SUPABASE_URL)
const SUPABASE_ANON_KEY = clean(import.meta.env.VITE_SUPABASE_ANON_KEY)

export const supabaseConfigured = /^https?:\/\//.test(SUPABASE_URL) && !!SUPABASE_ANON_KEY
export const desktopAccountPublishableKey = isDesktop ? SUPABASE_ANON_KEY : null
export const isDeletionTestProject = isDesktop && SUPABASE_URL.replace(/\/$/, '') === 'https://zthtkoekvxplppxanwiu.supabase.co'
export const isDeletionTestEnabled = isDeletionTestProject && import.meta.env.VITE_FALCONBROOM_TEST_ACCOUNT_DELETION === '1'
export const isAccountDeletionUiEnabled = !isDesktop &&
  import.meta.env.VITE_FALCONBROOM_ACCOUNT_DELETION_ENABLED === '1'
export const testDeletionPublishableKey = isDeletionTestProject ? SUPABASE_ANON_KEY : null
export const passwordRecoveryTracker = createPasswordRecoveryTracker(
  isPasswordRecoveryCallback(typeof window === 'undefined' ? null : window.location),
)

if (!supabaseConfigured) {
  console.warn('VITE_SUPABASE_URL or VITE_SUPABASE_ANON_KEY is missing or invalid; sign-in is unavailable')
  try { window.__FB_CONFIG_ERROR = 'Sign-in is not configured in this build (the Supabase URL or key was missing when it was built).' } catch (e) {}
}

// A placeholder keeps the app loading when the settings are missing; sign-in then fails with a clear error.
export const supabase = createClient(
  supabaseConfigured ? SUPABASE_URL : 'https://not-configured.invalid',
  supabaseConfigured ? SUPABASE_ANON_KEY : 'not-configured',
  isDesktop ? { auth: { storage: credentialStorage } } : {},
)

supabase.auth.onAuthStateChange(event => {
  if (event === 'PASSWORD_RECOVERY') passwordRecoveryTracker.activate()
})

export default supabase
