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

function buildApiError(response, data, fallbackMessage) {
  const message = data?.message || data?.error || fallbackMessage || `Request failed (${response.status})`;
  const error = new Error(message);
  error.status = response.status;
  error.code = typeof data?.error === 'string' ? data.error : null;
  error.details = Array.isArray(data?.details) ? data.details : null;
  error.retryAfter = typeof data?.retry_after === 'number' && Number.isFinite(data.retry_after)
    ? data.retry_after
    : null;
  error.requestId = (typeof data?.request_id === 'string' && data.request_id)
    || response.headers?.get?.('X-Request-Id')
    || null;
  return error;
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
    throw buildApiError(response, data);
  }
  return data;
}

function parseSseBlock(rawBlock) {
  const lines = rawBlock.split(/\r?\n/);
  let event = 'message';
  const dataLines = [];
  for (const line of lines) {
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('event:')) {
      event = line.slice(6).trim() || 'message';
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (!dataLines.length) return null;
  const rawData = dataLines.join('\n');
  try {
    return { event, data: JSON.parse(rawData) };
  } catch {
    return { event, data: rawData };
  }
}

export async function apiStream(path, options = {}, onEvent) {
  const method = (options.method || 'POST').toUpperCase();
  const needsCsrf = !['GET', 'HEAD', 'OPTIONS'].includes(method);
  const response = await fetch(path, {
    credentials: 'same-origin',
    ...options,
    headers: {
      Accept: 'text/event-stream',
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(needsCsrf ? csrfHeaders() : {}),
      ...options.headers,
    },
  });

  if (!response.ok) {
    let data = null;
    let text = '';
    try {
      text = await response.text();
      data = text ? JSON.parse(text) : null;
    } catch {
      data = null;
    }
    throw buildApiError(response, data, text && !data ? text.slice(0, 240) : undefined);
  }

  const contentType = (response.headers?.get?.('content-type') || '').toLowerCase();
  if (contentType.includes('application/json') || !response.body?.getReader) {
    const data = await response.json();
    const event = data?.status === 'interrupted' ? 'interrupted' : 'completed';
    onEvent?.({ event, data });
    return data;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let finalPayload = null;

  const processBuffer = (flushAll = false) => {
    const parts = buffer.split(/\r?\n\r?\n/);
    if (flushAll) {
      buffer = '';
    } else {
      buffer = parts.pop() || '';
    }
    for (const part of parts) {
      const parsed = parseSseBlock(part);
      if (!parsed) continue;
      onEvent?.(parsed);
      if (parsed.event === 'completed' || parsed.event === 'interrupted') {
        finalPayload = parsed.data;
      }
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    processBuffer(false);
  }
  buffer += decoder.decode();
  if (buffer.trim()) processBuffer(true);

  return finalPayload;
}
