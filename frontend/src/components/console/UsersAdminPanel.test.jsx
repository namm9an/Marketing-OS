import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import UsersAdminPanel from './UsersAdminPanel';

const sampleUsers = [
  {
    id: 'u-admin',
    tenant_id: 't-1',
    username: 'admin',
    email: 'admin@acme.test',
    role: 'admin',
    is_active: true,
    password_changed_at: '2026-12-26T10:00:00Z',
    locked: false,
  },
  {
    id: 'u-op',
    tenant_id: 't-1',
    username: 'bob',
    email: 'bob@acme.test',
    role: 'operator',
    is_active: true,
    password_changed_at: '2026-12-26T09:00:00Z',
    locked: true,
  },
];

describe('UsersAdminPanel', () => {
  it('lists tenant users with locked badge and creates a new user', async () => {
    let users = [...sampleUsers];
    const fetchMock = vi.fn(async (url, options = {}) => {
      if (url === '/api/v1/users' && (!options.method || options.method === 'GET')) {
        return { ok: true, status: 200, json: async () => ({ success: true, users }) };
      }
      if (url === '/api/v1/users' && options.method === 'POST') {
        const body = JSON.parse(options.body);
        const created = {
          id: 'u-new',
          tenant_id: 't-1',
          username: body.username,
          email: body.email || null,
          role: body.role,
          is_active: body.is_active,
          password_changed_at: '2026-12-27T00:00:00Z',
          locked: false,
        };
        users = [...users, created];
        return { ok: true, status: 201, json: async () => ({ success: true, user: created }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<UsersAdminPanel role="admin" currentUsername="admin" tenantId="t-1" organization="Acme" />);
    expect(await screen.findByText('bob')).toBeVisible();
    expect(screen.getByText('locked')).toBeVisible();

    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'carol' } });
    fireEvent.change(screen.getByLabelText('Initial Password'), { target: { value: ' correct horse battery ' } });
    fireEvent.change(screen.getByLabelText('Role'), { target: { value: 'viewer' } });
    fireEvent.change(screen.getByLabelText('Email (optional)'), { target: { value: 'carol@acme.test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create User' }));

    expect(await screen.findByText('Created user carol.')).toBeVisible();
    const postCall = fetchMock.mock.calls.find(([u, o]) => u === '/api/v1/users' && o?.method === 'POST');
    expect(JSON.parse(postCall[1].body)).toEqual({
      username: 'carol',
      password: ' correct horse battery ',
      role: 'viewer',
      email: 'carol@acme.test',
      is_active: true,
    });
    expect(screen.getByLabelText('Initial Password')).toHaveValue('');
    expect(await screen.findByText('carol')).toBeVisible();
  });

  it('updates user role and clears user email via PATCH', async () => {
    const fetchMock = vi.fn(async (url, options = {}) => {
      if (url === '/api/v1/users') {
        return { ok: true, status: 200, json: async () => ({ success: true, users: sampleUsers }) };
      }
      if (url === '/api/v1/users/u-op' && options.method === 'PATCH') {
        return { ok: true, status: 200, json: async () => ({ success: true, user: sampleUsers[1] }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<UsersAdminPanel role="admin" currentUsername="admin" />);
    await screen.findByText('bob');

    fireEvent.change(screen.getByLabelText('Role for bob'), { target: { value: 'cmo_reviewer' } });
    expect(await screen.findByText('Updated role for bob to cmo_reviewer.')).toBeVisible();

    const editButtons = screen.getAllByRole('button', { name: 'Edit email' });
    fireEvent.click(editButtons[1]);
    fireEvent.change(screen.getByLabelText('Email for bob'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Cleared email for bob.')).toBeVisible();

    const patchCalls = fetchMock.mock.calls.filter(([u, o]) => u === '/api/v1/users/u-op' && o?.method === 'PATCH');
    expect(JSON.parse(patchCalls[0][1].body)).toEqual({ role: 'cmo_reviewer' });
    expect(JSON.parse(patchCalls[1][1].body)).toEqual({ email: null });
  });

  it('shows 409 conflict when backend blocks self-demotion or deactivation', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
      if (url === '/api/v1/users') {
        return { ok: true, status: 200, json: async () => ({ success: true, users: sampleUsers }) };
      }
      if (url === '/api/v1/users/u-admin' && options.method === 'PATCH') {
        return {
          ok: false,
          status: 409,
          json: async () => ({ error: 'conflict', message: 'Cannot deactivate your own account.' }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    }));

    render(<UsersAdminPanel role="admin" currentUsername="admin" />);
    await screen.findByText('admin');
    fireEvent.click(screen.getAllByRole('button', { name: 'Deactivate' })[0]);
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot deactivate your own account.');
  });

  it('issues one-time reset token and unlocks or revokes sessions', async () => {
    const onSessionExpired = vi.fn();
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (url === '/api/v1/users') {
        return { ok: true, status: 200, json: async () => ({ success: true, users: sampleUsers }) };
      }
      if (url === '/api/v1/users/u-op/reset-token') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ success: true, reset_token: 'assay_rst_demo_token', expires_at: 1800000000 }),
        };
      }
      if (url === '/api/v1/users/u-op/unlock') {
        return { ok: true, status: 200, json: async () => ({ success: true, user_id: 'u-op', unlocked: true }) };
      }
      if (url === '/api/v1/users/u-op/revoke-sessions') {
        return { ok: true, status: 200, json: async () => ({ success: true, user_id: 'u-op', sessions_revoked: 3 }) };
      }
      if (url === '/api/v1/users/u-admin/revoke-sessions') {
        return { ok: true, status: 200, json: async () => ({ success: true, user_id: 'u-admin', sessions_revoked: 1 }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    }));

    render(<UsersAdminPanel role="admin" currentUsername="admin" onSessionExpired={onSessionExpired} />);
    await screen.findByText('bob');

    fireEvent.click(screen.getAllByRole('button', { name: 'Reset token' })[1]);
    expect(await screen.findByText('assay_rst_demo_token')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss reset token' }));
    await waitFor(() => expect(screen.queryByText('assay_rst_demo_token')).not.toBeInTheDocument());

    fireEvent.click(screen.getAllByRole('button', { name: 'Unlock' })[1]);
    expect(await screen.findByText('Cleared login lockout for bob.')).toBeVisible();

    fireEvent.click(screen.getAllByRole('button', { name: 'Revoke sessions' })[1]);
    expect(await screen.findByText('Revoked 3 session(s) for bob.')).toBeVisible();
    expect(onSessionExpired).not.toHaveBeenCalled();

    fireEvent.click(screen.getAllByRole('button', { name: 'Revoke sessions' })[0]);
    await waitFor(() => {
      expect(onSessionExpired).toHaveBeenCalledWith('All sessions for your account were revoked. Sign in again.');
    });
  });

  it('blocks non-admin role without fetching /api/v1/users', () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    render(<UsersAdminPanel role="operator" currentUsername="bob" />);
    expect(screen.getByText(/requires the/i)).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
