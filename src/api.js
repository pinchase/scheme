const base = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000/api'
export function token() { return localStorage.getItem('tawi_access') }
export async function api(path, options = {}) {
  const response = await fetch(`${base}${path}`, { ...options, headers: { 'Content-Type': 'application/json', ...(token() ? { Authorization: `Bearer ${token()}` } : {}), ...options.headers } })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.detail || 'Request failed')
  return data
}
export async function login(email, password) {
  const result = await api('/auth/token/', { method: 'POST', body: JSON.stringify({ email, password }) })
  localStorage.setItem('tawi_access', result.access); localStorage.setItem('tawi_refresh', result.refresh); return result
}
export function logout() { localStorage.removeItem('tawi_access'); localStorage.removeItem('tawi_refresh') }
