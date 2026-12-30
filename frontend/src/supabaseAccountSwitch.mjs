export function watchSupabaseAccount(auth, onChange) {
  let current
  const { data } = auth.onAuthStateChange((_event, session) => {
    const id = typeof session?.user?.id === 'string' ? session.user.id : null
    if (id !== current) {
      current = id
      onChange(id)
    }
  })
  return () => data.subscription.unsubscribe()
}
