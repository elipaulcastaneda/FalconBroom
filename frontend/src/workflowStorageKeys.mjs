const STORAGE_KEY_NAMES = {
  history: 'upload-history',
  drafts: 'upload-drafts',
  checkpoints: 'workflow-checkpoints',
}

export function browserWorkflowStorageKey(kind, owner) {
  const name = STORAGE_KEY_NAMES[kind]
  if (!name || typeof owner !== 'string' || !owner.trim()) return null
  return `falconbroom:account:${owner.trim().toLowerCase()}:${name}`
}