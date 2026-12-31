import test from 'node:test'
import assert from 'node:assert/strict'
import { saveResponseAsFile } from '../src/browserFileAccess.mjs'

test('Save As opens the picker from the user action and streams the authenticated response', async () => {
  const originalWindow = globalThis.window
  const calls = []
  const saved = []
  globalThis.window = {
    showSaveFilePicker: async options => {
      calls.push(['picker', options.suggestedName])
      return {
        createWritable: async () => new WritableStream({
          write: chunk => saved.push(Buffer.from(chunk).toString()),
          close: () => calls.push(['closed']),
        }),
      }
    },
  }
  try {
    await saveResponseAsFile(async (url, options) => {
      calls.push(['request', url, options.method])
      return new Response('output bytes')
    }, '/download/output.csv', 'output.csv')
    assert.deepEqual(calls, [
      ['picker', 'output.csv'],
      ['request', '/download/output.csv', 'GET'],
      ['closed'],
    ])
    assert.deepEqual(saved, ['output bytes'])
  } finally {
    globalThis.window = originalWindow
  }
})

test('Save As surfaces server errors without creating a file', async () => {
  const originalWindow = globalThis.window
  let writableCreated = false
  globalThis.window = {
    showSaveFilePicker: async () => ({
      createWritable: async () => { writableCreated = true },
    }),
  }
  try {
    await assert.rejects(
      saveResponseAsFile(async () => new Response(JSON.stringify({ detail: 'Access denied' }), {
        status: 403, headers: { 'Content-Type': 'application/json' },
      }), '/download/private.csv', 'private.csv'),
      /Access denied/,
    )
    assert.equal(writableCreated, false)
  } finally {
    globalThis.window = originalWindow
  }
})

test('Save As explains when the browser lacks the file picker', async () => {
  const originalWindow = globalThis.window
  globalThis.window = {}
  try {
    await assert.rejects(saveResponseAsFile(fetch, '/download/output.csv', 'output.csv'), /not supported/)
  } finally {
    globalThis.window = originalWindow
  }
})
