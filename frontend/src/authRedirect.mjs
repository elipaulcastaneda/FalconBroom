export function authRedirectUrl(baseUrl, origin) {
  return new URL(baseUrl, origin).href
}
