export function isPasswordRecoveryCallback(location) {
  if (!location) return false
  const search = new URLSearchParams(location.search || '')
  const hash = new URLSearchParams((location.hash || '').replace(/^#/, ''))
  return search.get('type') === 'recovery' || hash.get('type') === 'recovery'
}

export function createPasswordRecoveryTracker(initiallyActive = false) {
  let active = initiallyActive
  const listeners = new Set()

  return {
    get active() {
      return active
    },
    activate() {
      if (active) return
      active = true
      listeners.forEach(listener => listener())
    },
    subscribe(listener) {
      listeners.add(listener)
      if (active) listener()
      return () => listeners.delete(listener)
    },
  }
}
