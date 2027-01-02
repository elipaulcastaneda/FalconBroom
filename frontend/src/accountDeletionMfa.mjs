const FACTOR_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const TOTP_CODE = /^\d{6}$/
const MAX_STEP_UP_AGE_SECONDS = 300
const MAX_FUTURE_SKEW_SECONDS = 30
const SUPPORTED_FACTORS = new Set(['totp', 'webauthn'])
const MFA_METHODS = {
  totp: new Set(['totp', 'mfa/totp']),
  webauthn: new Set(['webauthn', 'mfa/webauthn']),
}

function verifiedFactors(data) {
  if (!Array.isArray(data?.all) || data.all.some(factor =>
    !factor || typeof factor.id !== 'string' || !FACTOR_ID.test(factor.id) ||
    typeof factor.factor_type !== 'string' ||
    !['verified', 'unverified'].includes(factor.status)
  )) {
    throw new Error('MFA factor list is invalid')
  }
  return data.all.filter(factor => factor.status === 'verified')
}

function sessionData(data) {
  if (!data || typeof data.access_token !== 'string' || !data.access_token) {
    throw new Error('MFA verification did not return a refreshed session')
  }
  return data
}

function validatedWebAuthnConfig(config) {
  if (!config || typeof config.rpId !== 'string' || !config.rpId.trim() ||
      !Array.isArray(config.rpOrigins) || !config.rpOrigins.length) {
    throw new Error('WebAuthn relying-party configuration is missing')
  }
  const rpId = config.rpId.trim().toLowerCase()
  const rpOrigins = [...new Set(config.rpOrigins.map(value => {
    if (typeof value !== 'string') throw new Error('WebAuthn origin configuration is invalid')
    let origin
    try {
      const parsed = new URL(value)
      if (parsed.origin !== value || !['https:', 'http:'].includes(parsed.protocol) ||
          (parsed.protocol === 'http:' && parsed.hostname !== 'localhost' &&
            parsed.hostname !== '127.0.0.1')) {
        throw new Error()
      }
      origin = parsed.origin
      const host = parsed.hostname.toLowerCase()
      if (host !== rpId && !host.endsWith(`.${rpId}`)) throw new Error()
    } catch {
      throw new Error('WebAuthn origin is not valid for the configured relying-party ID')
    }
    return origin
  }))]
  if (typeof window !== 'undefined' && !rpOrigins.includes(window.location.origin)) {
    throw new Error('The current website origin is not allowed for WebAuthn')
  }
  return { rpId, rpOrigins }
}

function hasRecentStepUp(assurance, factorType, now) {
  if (assurance?.currentLevel !== 'aal2' ||
      !Array.isArray(assurance.currentAuthenticationMethods)) return false
  const nowSeconds = Math.floor(now / 1000)
  return assurance.currentAuthenticationMethods.some(method =>
    method && typeof method === 'object' &&
    MFA_METHODS[factorType]?.has(method.method) &&
    Number.isFinite(method.timestamp) &&
    method.timestamp >= nowSeconds - MAX_STEP_UP_AGE_SECONDS &&
    method.timestamp <= nowSeconds + MAX_FUTURE_SKEW_SECONDS
  )
}

async function verifyRecentStepUp(auth, data, factorType, now) {
  const verified = sessionData(data)
  const { data: assurance, error } =
    await auth.mfa.getAuthenticatorAssuranceLevel(verified.access_token)
  if (error || !hasRecentStepUp(assurance, factorType, now)) {
    throw new Error(`A recent ${factorType === 'totp' ? 'TOTP' : 'WebAuthn'} verification could not be confirmed.`)
  }
  return verified
}

export async function listDeletionMfaFactors(auth) {
  const { data, error } = await auth.mfa.listFactors()
  if (error) throw new Error('Could not load account MFA factors')
  const factors = verifiedFactors(data)
  const list = type => factors
    .filter(factor => factor.factor_type === type)
    .map(factor => ({
      id: factor.id,
      type,
      label: typeof factor.friendly_name === 'string' && factor.friendly_name.trim()
        ? factor.friendly_name.trim()
        : type === 'totp' ? 'Authenticator' : 'Security key or passkey',
    }))
  return {
    totp: list('totp'),
    webauthn: list('webauthn'),
    unsupported: factors.some(factor => !SUPPORTED_FACTORS.has(factor.factor_type)),
  }
}

export async function completeDeletionMfaStepUp(
  auth, factorId, factorType, code, webauthnConfig, now = Date.now(),
) {
  const { data: factorData, error: factorError } = await auth.mfa.listFactors()
  if (factorError) throw new Error('Could not verify account MFA factors')
  const factors = verifiedFactors(factorData)
  if (!factors.length) return null

  if (!SUPPORTED_FACTORS.has(factorType) ||
      typeof factorId !== 'string' || !FACTOR_ID.test(factorId) ||
      !factors.some(factor => factor.id === factorId && factor.factor_type === factorType)) {
    throw new Error('Select a verified TOTP authenticator or WebAuthn credential for deletion.')
  }

  let data
  if (factorType === 'totp') {
    if (typeof code !== 'string' || !TOTP_CODE.test(code)) {
      throw new Error('Enter the six-digit code from your authenticator.')
    }
    const result = await auth.mfa.challengeAndVerify({ factorId, code })
    if (result.error) throw new Error('MFA verification failed. Check the code and try again.')
    data = result.data
  } else {
    const api = auth.mfa.webauthn
    if (!api || typeof api.authenticate !== 'function') {
      throw new Error('Supabase WebAuthn MFA is unavailable in this client.')
    }
    const result = await api.authenticate({
      factorId,
      webauthn: validatedWebAuthnConfig(webauthnConfig),
    })
    if (result.error) throw new Error('WebAuthn verification failed. Try again or use another verified factor.')
    data = result.data
  }
  return verifyRecentStepUp(auth, data, factorType, now)
}

export async function registerDeletionWebAuthnFactor(
  auth, friendlyName, webauthnConfig, now = Date.now(),
) {
  if (typeof friendlyName !== 'string' || !friendlyName.trim() || friendlyName.length > 100) {
    throw new Error('Enter a security-key name of 1 to 100 characters.')
  }
  const api = auth.mfa.webauthn
  if (!api || typeof api.register !== 'function') {
    throw new Error('Supabase WebAuthn MFA is unavailable in this client.')
  }
  const result = await api.register({
    friendlyName: friendlyName.trim(),
    webauthn: validatedWebAuthnConfig(webauthnConfig),
  })
  if (result.error) {
    throw new Error('Could not register a WebAuthn credential. Check project support and relying-party settings.')
  }
  return verifyRecentStepUp(auth, result.data, 'webauthn', now)
}
