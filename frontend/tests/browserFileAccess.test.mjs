import test from 'node:test'
import assert from 'node:assert/strict'
import { saveResponseAsFile, saveResponseToDirectory } from '../src/browserFileAccess.mjs'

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

test('Save to folder streams the authenticated response and does not overwrite an existing file', async () => {
  const originalWindow = globalThis.window
  const saved = []
  let exists = false
  globalThis.window = {
    showDirectoryPicker: async options => {
      assert.deepEqual(options, { mode: 'readwrite' })
      return {
        getFileHandle: async (name, settings) => {
          assert.equal(name, 'run-output.csv')
          if (!settings.create && exists) return {}
          if (!settings.create) throw new DOMException('missing', 'NotFoundError')
          exists = true
          return {
            createWritable: async () => new WritableStream({
              write: chunk => saved.push(Buffer.from(chunk).toString()),
            }),
          }
        },
      }
    },
  }
  try {
    let requested = 0
    assert.equal(await saveResponseToDirectory(async () => {
      requested += 1
      return new Response('output bytes')
    }, '/download/output.csv', 'run-output.csv'), 'run-output.csv')
    assert.deepEqual(saved, ['output bytes'])

    await assert.rejects(
      saveResponseToDirectory(async () => {
        requested += 1
        return new Response('replacement')
      }, '/download/output.csv', 'run-output.csv'),
      /already exists/,
    )
    assert.equal(requested, 1)
  } finally {
    globalThis.window = originalWindow
  }
})

test('Save to folder rejects unsafe names and unavailable browser support', async () => {
  const originalWindow = globalThis.window
  globalThis.window = { showDirectoryPicker: async () => ({ getFileHandle: async () => { throw new Error('should not run') } }) }
  try {
    await assert.rejects(saveResponseToDirectory(fetch, '/download/output.csv', '../output.csv'), /filename is invalid/)
    globalThis.window = {}
    await assert.rejects(saveResponseToDirectory(fetch, '/download/output.csv', 'output.csv'), /not supported/)
  } finally {
    globalThis.window = originalWindow
  }
})

test('Save to folder does not remove a file after an interrupted write', async () => {
  const originalWindow = globalThis.window
  let exists = false
  let removed = false
  globalThis.window = {
    showDirectoryPicker: async () => ({
      getFileHandle: async (_name, options) => {
        if (!options.create && exists) return {}
        if (!options.create) throw new DOMException('missing', 'NotFoundError')
        exists = true
        return {
          createWritable: async () => new WritableStream({
            write: () => { throw new Error('disk full') },
          }),
        }
      },
      removeEntry: async () => { removed = true; exists = false },
    }),
  }
  try {
    await assert.rejects(
      saveResponseToDirectory(async () => new Response('partial'), '/download/output.csv', 'output.csv'),
      /incomplete file may remain/,
    )
    assert.equal(exists, true)
    assert.equal(removed, false)
  } finally {
    globalThis.window = originalWindow
  }
})
