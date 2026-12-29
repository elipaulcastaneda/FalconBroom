const workflowKinds = new Set(['history', 'drafts', 'checkpoints'])

export function browserWorkflowStorageKey(kind, owner) {
  if (!workflowKinds.has(kind) || typeof owner !== 'string' || !owner.trim()) return null
  return `falconbroom-web-${kind}:${owner.trim().toLowerCase()}`
}
