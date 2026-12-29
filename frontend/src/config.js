const isDesktop = typeof window !== 'undefined' && Boolean(window.__TAURI_INTERNALS__)
const runtime = typeof window !== 'undefined' ? window.__FALCONBROOM_BACKEND_URL : undefined
const configured = runtime || import.meta.env.VITE_API_URL || ''
const apiUrl = configured || (import.meta.env.DEV ? 'http://127.0.0.1:3009' : '')

export const BACKEND = apiUrl.replace(/\/+$/, '')
export const browserConfigError = (() => {
  if (isDesktop || !import.meta.env.PROD) return ''
  if (!configured) return 'This web build is missing VITE_API_URL.'
  try {
    if (new URL(configured).protocol !== 'https:') {
      return 'The web API URL must use HTTPS.'
    }
  } catch {
    return 'VITE_API_URL must be an absolute HTTPS URL.'
  }
  return ''
})()
