import { expect, it, vi } from 'vitest';
import { apiJson, apiStream } from './api';

it('preserves structured API guidance on a rejected request', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 429,
    json: async () => ({ error: 'rate_limited', message: 'Retry after 60 seconds' }) })));
  await expect(apiJson('/api/run')).rejects.toThrow('Retry after 60 seconds');
});

it('reports a wrong-origin HTML response as a connection problem', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => { throw new SyntaxError('HTML'); } })));
  await expect(apiJson('/api/me')).rejects.toThrow(/Check the server connection/);
});

it('attaches structured error metadata including code, retryAfter, and requestId', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: false,
    status: 429,
    headers: { get: (name) => (name === 'X-Request-Id' ? 'req-header-1' : null) },
    json: async () => ({
      error: 'quota_exceeded',
      message: 'Daily quota exhausted',
      retry_after: 42,
      details: [{ field: 'goal', reason: 'too short' }],
    }),
  })));
  await expect(apiJson('/api/run')).rejects.toMatchObject({
    message: 'Daily quota exhausted',
    status: 429,
    code: 'quota_exceeded',
    retryAfter: 42,
    requestId: 'req-header-1',
    details: [{ field: 'goal', reason: 'too short' }],
  });
});

it('streams SSE node, interrupted, and completed events via apiStream', async () => {
  const encoder = new TextEncoder();
  const chunks = [
    ': keepalive\n\n',
    'event: node\ndata: {"node":"build_brief_pack"}\n\n',
    'event: node\ndata: {"node":"draft"}\n\n',
    'event: completed\ndata: {"status":"completed","thread_id":"t-1","decision_id":"d-1"}\n\n',
  ];
  let idx = 0;
  const body = {
    getReader: () => ({
      read: async () => {
        if (idx >= chunks.length) return { done: true, value: undefined };
        return { done: false, value: encoder.encode(chunks[idx++]) };
      },
    }),
  };
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    status: 200,
    headers: { get: () => 'text/event-stream' },
    body,
  })));
  const seen = [];
  const final = await apiStream('/api/v1/agents/social/content/stream', { body: '{}' }, (ev) => seen.push(ev));
  expect(seen.map((e) => e.event)).toEqual(['node', 'node', 'completed']);
  expect(final).toEqual({ status: 'completed', thread_id: 't-1', decision_id: 'd-1' });
});

it('surfaces structured errors when apiStream returns non-2xx', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: false,
    status: 403,
    headers: { get: () => 'req-err-9' },
    text: async () => JSON.stringify({ error: 'forbidden_role', message: 'Insufficient role' }),
  })));
  await expect(apiStream('/api/v1/agents/social/content/stream', { body: '{}' })).rejects.toMatchObject({
    status: 403,
    code: 'forbidden_role',
    requestId: 'req-err-9',
    message: 'Insufficient role',
  });
});
