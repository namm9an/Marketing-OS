import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import IntegrationsPanel from './IntegrationsPanel';

const READY_PAYLOAD = { status: 'ready', database: 'connected', redis: 'connected' };
const AGENT_CARD = {
  name: 'Assay Marketing Strategy OS',
  version: '2.0.0',
  protocolVersion: '0.2.1',
  skills: [{ id: 'branding', name: 'Branding Specialist', description: 'Positioning grounded in corpus facts.' }],
};

describe('IntegrationsPanel', () => {
  it('renders readiness, A2A skills, and admin M2M key lifecycle with one-time reveal', async () => {
    let keysList = [{ id: 'k-1', name: 'existing-bot', key_prefix: 'assay_k_1111', role: 'operator', scopes: ['read'], daily_limit: 50, burst_limit: 10, active: true }];
    const fetchMock = vi.fn(async (url, opts) => {
      if (url === '/readyz') return { ok: true, status: 200, json: async () => READY_PAYLOAD };
      if (url === '/.well-known/agent.json') return { ok: true, status: 200, json: async () => AGENT_CARD };
      if (url === '/api/v1/m2m/keys' && (!opts?.method || opts.method === 'GET')) {
        return { ok: true, status: 200, json: async () => ({ success: true, keys: keysList }) };
      }
      if (url === '/api/v1/m2m/keys' && opts?.method === 'POST') {
        const created = { id: 'k-2', name: 'ci-runner', key_prefix: 'assay_k_2222', role: 'operator', scopes: ['read', 'execute_ai'], daily_limit: 100, burst_limit: 60, active: true };
        keysList = [created, ...keysList];
        return { ok: true, status: 200, json: async () => ({ success: true, key: { ...created, api_key: 'assay_k_synthetic_secret_once' } }) };
      }
      if (url === '/api/v1/m2m/keys/k-1' && opts?.method === 'DELETE') {
        keysList = keysList.map((k) => (k.id === 'k-1' ? { ...k, active: false } : k));
        return { ok: true, status: 200, json: async () => ({ success: true, revoked: true }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<IntegrationsPanel role="admin" tenantId="default" organization="Acme" />);
    expect(await screen.findAllByText('connected')).toHaveLength(2);
    expect(await screen.findByText('Branding Specialist')).toBeVisible();
    expect(await screen.findByText('existing-bot')).toBeVisible();

    fireEvent.change(screen.getByLabelText('Key Name'), { target: { value: 'ci-runner' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create Key' }));
    expect(await screen.findByText('assay_k_synthetic_secret_once')).toBeVisible();
    expect(screen.getByText(/will not be shown again/)).toBeVisible();

    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Revoke' })).toHaveLength(2));
    fireEvent.click(screen.getAllByRole('button', { name: 'Revoke' })[1]);
    expect(await screen.findByText('revoked')).toBeVisible();
  });

  it('hides M2M key management and skips fetching keys for non-admin roles', async () => {
    const fetchMock = vi.fn(async (url) => {
      if (url === '/readyz') return { ok: true, status: 200, json: async () => READY_PAYLOAD };
      if (url === '/.well-known/agent.json') return { ok: true, status: 200, json: async () => AGENT_CARD };
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<IntegrationsPanel role="operator" tenantId="default" />);
    expect(await screen.findByText(/requires the/i)).toBeVisible();
    expect(fetchMock.mock.calls.some(([url]) => url === '/api/v1/m2m/keys')).toBe(false);
  });
});
