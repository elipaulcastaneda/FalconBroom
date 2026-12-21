import React from 'react'

const ACTIONS = {
  normalize: { column: '', params: { case: 'lower' } },
  deduplicate: { column: null, params: {} },
  rename: { column: '', params: { new_name: '' } },
  drop_column: { column: '', params: {} },
  filter_rows: { column: '', params: { op: 'equals', mode: 'keep', value: '' } },
  replace_values: { column: '', params: { find: '', replace: '', match: 'exact' } },
  split_column: { column: '', params: { delimiter: ',', new_names: ['', ''], keep_original: false } },
  merge_columns: { column: [], params: { new_name: '', separator: ' ', keep_originals: false, skip_empty: true } },
  calculate: { column: null, params: { new_name: '', left: '', op: 'add', right_value: '' } },
  group_summarize: { column: [], params: { aggregations: [{ function: 'count', new_name: 'Rows' }] } },
  delete_row: { column: null, params: { row: 2 } },
  delete_rows_where: { column: '', params: { equals: '' } },
  insert_row: { column: null, params: { row: 2 } },
  insert_column: { column: null, params: { position: 1, new_name: '' } },
}
const FILTERS = ['equals', 'not_equals', 'contains', 'not_contains', 'starts_with', 'ends_with',
  'greater_than', 'less_than', 'at_least', 'at_most', 'is_empty', 'not_empty', 'in_list']
const SUMMARIES = ['count', 'sum', 'average', 'min', 'max']

function ListInput({ label, value, disabled, onChange }) {
  if (value != null && !Array.isArray(value)) return <p role="alert">Fix the {label.toLowerCase()} list in the JSON editor.</p>
  return <label>{label} (comma-separated)
    <input key={JSON.stringify(value)} defaultValue={(value || []).join(', ')} disabled={disabled}
      onBlur={event => onChange(event.target.value.split(',').map(item => item.trim()).filter(Boolean))} />
  </label>
}

function StepEditor({ step, disabled, onChange }) {
  const action = step.action
  const params = step.params || {}
  const change = (key, value) => onChange({ ...step, params: { ...params, [key]: value } })
  const text = (label, key) => <label>{label} <input value={params[key] ?? ''} disabled={disabled} onChange={event => change(key, event.target.value)} /></label>
  const checkbox = (label, key, fallback) => <label><input type="checkbox" checked={params[key] ?? fallback} disabled={disabled} onChange={event => change(key, event.target.checked)} /> {label}</label>
  const select = (label, key, options) => <label>{label} <select value={params[key] ?? options[0]} disabled={disabled} onChange={event => change(key, event.target.value)}>
    {options.map(option => <option key={option} value={option}>{option.replaceAll('_', ' ')}</option>)}
  </select></label>
  const noColumn = ['calculate', 'delete_row', 'insert_row', 'insert_column'].includes(action)
  const multipleColumns = ['deduplicate', 'drop_column', 'merge_columns', 'group_summarize'].includes(action)
  return <div>
    <label>Transformation <select value={action} disabled={disabled} onChange={event => {
      const next = event.target.value
      onChange({ action: next, ...structuredClone(ACTIONS[next]) })
    }}>{Object.keys(ACTIONS).map(item => <option key={item} value={item}>{item.replaceAll('_', ' ')}</option>)}</select></label>
    {!noColumn && (multipleColumns
      ? <ListInput label="Columns" value={Array.isArray(step.column) ? step.column : step.column ? [step.column] : []} disabled={disabled}
          onChange={columns => onChange({ ...step, column: columns.length ? columns : null })} />
      : <label>Column <input value={step.column || ''} disabled={disabled} onChange={event => onChange({ ...step, column: event.target.value })} /></label>)}
    {action === 'normalize' && select('Case', 'case', ['lower', 'upper', 'trim', 'title', 'capitalize'])}
    {action === 'rename' && text('New name', 'new_name')}
    {['delete_row', 'insert_row'].includes(action) && <label>Row <input type="number" min="2" value={params.row ?? ''} disabled={disabled} onChange={event => change('row', Number(event.target.value))} /></label>}
    {action === 'delete_rows_where' && text('Exact value', 'equals')}
    {action === 'insert_column' && <>{text('New name', 'new_name')}<label>Position <input type="number" min="1" value={params.position ?? ''} disabled={disabled} onChange={event => change('position', Number(event.target.value))} /></label></>}
    {action === 'filter_rows' && <>
      {select('Mode', 'mode', ['keep', 'remove'])}
      <label>Condition <select value={params.op || 'equals'} disabled={disabled} onChange={event => {
        const next = { ...params, op: event.target.value }
        delete next.value
        delete next.values
        if (next.op === 'in_list') next.values = []
        else if (!['is_empty', 'not_empty'].includes(next.op)) next.value = ''
        onChange({ ...step, params: next })
      }}>{FILTERS.map(op => <option key={op} value={op}>{op.replaceAll('_', ' ')}</option>)}</select></label>
      {params.op === 'in_list' ? <ListInput label="Values" value={params.values} disabled={disabled} onChange={value => change('values', value)} />
        : !['is_empty', 'not_empty'].includes(params.op) && text('Value', 'value')}
      {checkbox('Ignore case', 'ignore_case', false)}
    </>}
    {action === 'replace_values' && <>{text('Find', 'find')}{text('Replace with', 'replace')}{select('Match', 'match', ['exact', 'contains'])}{checkbox('Ignore case', 'ignore_case', false)}</>}
    {action === 'split_column' && <>{text('Delimiter', 'delimiter')}<ListInput label="New column names" value={params.new_names} disabled={disabled} onChange={value => change('new_names', value)} />{checkbox('Keep original', 'keep_original', false)}</>}
    {action === 'merge_columns' && <>{text('New name', 'new_name')}{text('Separator', 'separator')}{checkbox('Keep original columns', 'keep_originals', false)}{checkbox('Skip empty values', 'skip_empty', true)}</>}
    {action === 'calculate' && <>{text('New name', 'new_name')}{text('Left column', 'left')}{select('Operation', 'op', ['add', 'subtract', 'multiply', 'divide'])}
      <label>Right side <select value={'right_column' in params ? 'column' : 'number'} disabled={disabled} onChange={event => {
        const next = { ...params }; delete next.right_column; delete next.right_value
        next[event.target.value === 'column' ? 'right_column' : 'right_value'] = ''
        onChange({ ...step, params: next })
      }}><option value="number">Number</option><option value="column">Column</option></select></label>
      {text('Right value', 'right_column' in params ? 'right_column' : 'right_value')}
      <label>Decimal places (optional) <input type="number" min="0" max="10" value={params.decimals ?? ''} disabled={disabled} onChange={event => {
        const next = { ...params }
        if (event.target.value === '') delete next.decimals
        else next.decimals = Number(event.target.value)
        onChange({ ...step, params: next })
      }} /></label>
    </>}
    {action === 'group_summarize' && <fieldset><legend>Summaries</legend>
      {(params.aggregations || []).map((aggregation, index) => {
        const update = changes => change('aggregations', params.aggregations.map((item, i) => i === index ? { ...item, ...changes } : item))
        return <div key={index}>
          <label>Function <select value={aggregation.function} disabled={disabled} onChange={event => {
            const next = { ...aggregation, function: event.target.value }
            if (next.function === 'count') delete next.column
            else next.column = next.column || ''
            change('aggregations', params.aggregations.map((item, i) => i === index ? next : item))
          }}>{SUMMARIES.map(item => <option key={item}>{item}</option>)}</select></label>
          {aggregation.function !== 'count' && <label>Column <input value={aggregation.column || ''} disabled={disabled} onChange={event => update({ column: event.target.value })} /></label>}
          <label>Result name <input value={aggregation.new_name || ''} disabled={disabled} onChange={event => update({ new_name: event.target.value })} /></label>
          <button disabled={disabled} onClick={() => change('aggregations', params.aggregations.filter((_, i) => i !== index))}>Remove summary</button>
        </div>
      })}
      <button disabled={disabled} onClick={() => change('aggregations', [...(params.aggregations || []), { function: 'count', new_name: '' }])}>Add summary</button>
    </fieldset>}
  </div>
}

function RuleEditor({ rule, disabled, onChange }) {
  const rowRule = ['min_rows', 'max_rows'].includes(rule.type)
  const set = (key, value) => onChange({ ...rule, [key]: value })
  const optional = (key, value) => {
    const next = { ...rule }
    if (value === '') delete next[key]
    else next[key] = value
    onChange(next)
  }
  return <div>
    <label>Rule <select value={rule.type} disabled={disabled} onChange={event => {
      const type = event.target.value
      const next = { type, severity: rule.severity || 'block' }
      if (['min_rows', 'max_rows'].includes(type)) next.value = 0
      else next.column = ''
      if (type === 'allowed_values') next.values = []
      if (type === 'date_range') next.format = 'YYYY-MM-DD'
      onChange(next)
    }}>{['not_empty', 'unique', 'allowed_values', 'number_range', 'date_range', 'min_rows', 'max_rows'].map(type =>
      <option key={type} value={type}>{type.replaceAll('_', ' ')}</option>)}</select></label>
    <label>Severity <select value={rule.severity || 'block'} disabled={disabled} onChange={event => set('severity', event.target.value)}>
      <option value="block">Block unless manually overridden</option><option value="warn">Warn</option>
    </select></label>
    {rowRule
      ? <label>Rows <input type="number" min="0" value={rule.value ?? ''} disabled={disabled} onChange={event => set('value', Number(event.target.value))} /></label>
      : <label>Column <input value={rule.column || ''} disabled={disabled} onChange={event => set('column', event.target.value)} /></label>}
    {rule.type === 'allowed_values' && <ListInput label="Allowed values" value={rule.values} disabled={disabled} onChange={values => set('values', values)} />}
    {rule.type === 'date_range' && <label>Date format <select value={rule.format || 'YYYY-MM-DD'} disabled={disabled} onChange={event => set('format', event.target.value)}>
      {['YYYY-MM-DD', 'MM/DD/YYYY', 'DD/MM/YYYY'].map(format => <option key={format}>{format}</option>)}
    </select></label>}
    {['number_range', 'date_range'].includes(rule.type) && <>
      <label>Minimum <input value={rule.min ?? ''} disabled={disabled} onChange={event => optional('min', event.target.value)} /></label>
      <label>Maximum <input value={rule.max ?? ''} disabled={disabled} onChange={event => optional('max', event.target.value)} /></label>
    </>}
    {!rowRule && <>
      <label>Allowed failure percentage (optional) <input type="number" min="0" max="100" value={rule.max_failure_percent ?? ''} disabled={disabled} onChange={event => optional('max_failure_percent', event.target.value)} /></label>
      <label>Unavailable formulas <select value={rule.formula_policy || ''} disabled={disabled} onChange={event => optional('formula_policy', event.target.value)}>
        <option value="">Skip all formulas</option><option value="skip">Skip unavailable</option><option value="warn">Warn</option><option value="block">Block</option>
      </select></label>
    </>}
  </div>
}

export default function BranchGraphEditor({ graphText, setGraphText, workflow, disabled }) {
  let graph
  try { graph = JSON.parse(graphText) } catch { return <p role="alert">Fix the JSON definition before using the visual editor.</p> }
  if (!graph || !Array.isArray(graph.nodes) || !Array.isArray(graph.outputs)
      || graph.nodes.some(node => !node || typeof node !== 'object')
      || graph.outputs.some(output => !output || typeof output !== 'object' || !Array.isArray(output.rules)
        || output.rules.some(rule => !rule || typeof rule !== 'object'))) {
    return <p role="alert">Fix the graph nodes and output rules in the JSON editor before using the visual editor.</p>
  }
  const setGraph = next => setGraphText(JSON.stringify(next, null, 2))
  const setNode = (index, node) => setGraph({ ...graph, nodes: graph.nodes.map((item, i) => i === index ? node : item) })
  const setOutput = (index, output) => setGraph({ ...graph, outputs: graph.outputs.map((item, i) => i === index ? output : item) })
  const joins = workflow.join_template ? 1 + (workflow.additional_join_templates || []).length : 0
  const anchors = ['main', 'result', ...Array.from({ length: joins }, (_, i) => [`input${i + 2}`, `join${i + 1}`]).flat()]
  const stages = index => [...new Set([...anchors, ...graph.nodes.slice(0, index).map(item => item.id).filter(Boolean)])]
  const stageSelect = (label, value, available, change) => <label>{label} <select value={value || ''} disabled={disabled} onChange={event => change(event.target.value)}>
    <option value="">Select a stage</option>
    {value && !available.includes(value) && <option value={value}>Unavailable: {value}</option>}
    {available.map(name => <option key={name} value={name}>{name}</option>)}
  </select></label>
  return <div>
    <h4>Visual branch editor</h4>
    <p>Nodes run in order. Each node can use an earlier stage; save and approve a new draft before running it.</p>
    {graph.nodes.map((node, index) => <fieldset key={index}><legend>Node {index + 1}</legend>
      <label>Identifier <input value={node.id || ''} disabled={disabled} onChange={event => setNode(index, { ...node, id: event.target.value })} /></label>
      {node.type === 'join' ? <>
        {stageSelect('Left stage', node.left, stages(index), value => setNode(index, { ...node, left: value }))}
        {stageSelect('Right stage', node.right, stages(index), value => setNode(index, { ...node, right: value }))}
        <label>Left key <input value={node.left_key || ''} disabled={disabled} onChange={event => setNode(index, { ...node, left_key: event.target.value })} /></label>
        <label>Right key <input value={node.right_key || ''} disabled={disabled} onChange={event => setNode(index, { ...node, right_key: event.target.value })} /></label>
        <label>Join <select value={node.join_type} disabled={disabled} onChange={event => setNode(index, { ...node, join_type: event.target.value })}><option value="left">Left</option><option value="inner">Inner</option></select></label>
      </> : node.type === 'transform' && node.step && ACTIONS[node.step.action]
        && (!node.step.params || (typeof node.step.params === 'object' && !Array.isArray(node.step.params)))
        && (node.step.action !== 'group_summarize' || !node.step.params?.aggregations
          || (Array.isArray(node.step.params.aggregations) && node.step.params.aggregations.every(item => item && typeof item === 'object'))) ? <>
        {stageSelect('Input stage', node.input, stages(index), value => setNode(index, { ...node, input: value }))}
        <StepEditor step={node.step} disabled={disabled} onChange={step => setNode(index, { ...node, step })} />
      </> : <p role="alert">This node must be edited in the advanced JSON editor.</p>}
      <button disabled={disabled} onClick={() => setGraph({ ...graph, nodes: graph.nodes.filter((_, i) => i !== index) })}>Remove node</button>
    </fieldset>)}
    <button disabled={disabled || graph.nodes.length >= 30} onClick={() => setGraph({ ...graph, nodes: [...graph.nodes, { id: '', type: 'transform', input: 'result', step: { action: 'normalize', ...structuredClone(ACTIONS.normalize) } }] })}>Add transformation node</button>
    <button disabled={disabled || graph.nodes.length >= 30} onClick={() => setGraph({ ...graph, nodes: [...graph.nodes, { id: '', type: 'join', left: 'result', right: 'main', left_key: '', right_key: '', join_type: 'left' }] })}>Add join node</button>
    <h4>Named outputs</h4>
    {graph.outputs.map((output, index) => <fieldset key={index}><legend>Output {index + 1}</legend>
      <label>Name <input value={output.name || ''} disabled={disabled} onChange={event => setOutput(index, { ...output, name: event.target.value })} /></label>
      {stageSelect('Stage', output.node, stages(graph.nodes.length), value => setOutput(index, { ...output, node: value }))}
      <fieldset><legend>Output quality rules</legend>
        {output.rules.map((rule, ruleIndex) => <div key={ruleIndex}>
          <RuleEditor rule={rule} disabled={disabled} onChange={updated => setOutput(index, { ...output, rules: output.rules.map((item, i) => i === ruleIndex ? updated : item) })} />
          <button disabled={disabled} onClick={() => setOutput(index, { ...output, rules: output.rules.filter((_, i) => i !== ruleIndex) })}>Remove rule</button>
        </div>)}
        <button disabled={disabled} onClick={() => setOutput(index, { ...output, rules: [...output.rules, { type: 'not_empty', column: '', severity: 'block' }] })}>Add output rule</button>
      </fieldset>
      <button disabled={disabled} onClick={() => setGraph({ ...graph, outputs: graph.outputs.filter((_, i) => i !== index) })}>Remove output</button>
    </fieldset>)}
    <button disabled={disabled || graph.outputs.length >= 10} onClick={() => setGraph({ ...graph, outputs: [...graph.outputs, { name: '', node: 'result', rules: [] }] })}>Add named output</button>
  </div>
}
