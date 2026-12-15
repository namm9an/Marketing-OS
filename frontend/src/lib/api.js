export function csrfHeaders() {
  if (typeof document === 'undefined' || !document.cookie) return {};
  const match = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]*)/);
  if (!match || !match[1]) return {};
  try {
    const token = decodeURIComponent(match[1]);
    return token ? { 'X-CSRF-Token': token } : {};
  } catch {
    return {};
  }
}

export async function apiJson(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const needsCsrf = !['GET', 'HEAD', 'OPTIONS'].includes(method);
  const response = await fetch(path, {
    credentials: 'same-origin',
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(needsCsrf ? csrfHeaders() : {}),
      ...options.headers,
    },
  });
  let data;
  try { data = await response.json(); } catch {
    throw new Error('The API returned an unreadable response. Check the server connection.');
  }
  if (!response.ok || data?.error) {
    const error = new Error(data?.message || data?.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return data;
}
