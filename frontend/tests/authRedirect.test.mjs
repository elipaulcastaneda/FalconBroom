import test from 'node:test'
import assert from 'node:assert/strict'
import { authRedirectUrl } from '../src/authRedirect.mjs'

test('browser auth redirects return to the app subpath', () => {
  assert.equal(
    authRedirectUrl('/app/', 'https://falconbroom.com'),
    'https://falconbroom.com/app/',
  )
})

test('desktop auth redirects retain the current app origin root', () => {
  assert.equal(
    authRedirectUrl('/', 'tauri://localhost'),
    'tauri://localhost/',
  )
})
