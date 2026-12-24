import { test } from 'node:test'
import assert from 'node:assert/strict'
import { evidenceFor, formatEvidence } from '../src/workflowEvidence.mjs'

test('evidence omits row data, secret settings and full join paths', () => {
  const report = evidenceFor({
    id: 'workflowrun_1', workflow_name: 'example', input_name: 'input.csv',
    before: [['private row']], zip_passphrase: 'private passphrase',
    join: { source_path: 'C:\\private\\join.csv', sha256: 'abc', left_key: 'id' },
    steps: [{ action: 'filter', rows_before: 2, params: { value: 'private value' } }],
  })
  const text = JSON.stringify(report)
  assert.equal(report.joins[0].name, 'join.csv')
  assert.doesNotMatch(text, /private/)
  assert.equal(report.steps[0].rows_before, 2)
})

test('reports encode untrusted text safely in all three formats', () => {
  const run = { workflow_name: '</pre><script>alert(1)</script>', input_name: '```' }
  const json = formatEvidence(run, 'json')
  assert.equal(JSON.parse(json.text).workflow.name, run.workflow_name)
  const html = formatEvidence(run, 'html')
  assert.doesNotMatch(html.text, /<script>/)
  assert.match(html.text, /&lt;script&gt;/)
  const markdown = formatEvidence(run, 'md')
  assert.match(markdown.text, /^# Workflow evidence\n\n    \{/)
  assert.throws(() => formatEvidence(run, 'other'))
})
