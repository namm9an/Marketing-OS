import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import AccountPanel from './AccountPanel';

describe('AccountPanel', () => {
  it('changes password with exact spaces preserved and clears inputs', async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        sessions_revoked: 2,
        password_changed_at: '2026-12-27T00:00:00Z',
      }),
    }));
    vi.stubGlobal('fetch', fetchMock);

    render(<AccountPanel username="alice" role="operator" tenantId="t-1" organization="Acme" />);
    const currentInput = screen.getByLabelText('Current Password');
    const newInput = screen.getByLabelText('New Password');
    const confirmInput = screen.getByLabelText('Confirm New Password');

    fireEvent.change(currentInput, { target: { value: ' old pass phrase ' } });
    fireEvent.change(newInput, { target: { value: ' new pass phrase 123 ' } });
    fireEvent.change(confirmInput, { target: { value: ' new pass phrase 123 ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Password' }));

    expect(await screen.findByText(/Password updated\. 2 other session\(s\) signed out\./)).toBeVisible();
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/account/password');
    expect(JSON.parse(options.body)).toEqual({
      current_password: ' old pass phrase ',
      new_password: ' new pass phrase 123 ',
    });
    expect(currentInput).toHaveValue('');
    expect(newInput).toHaveValue('');
    expect(confirmInput).toHaveValue('');
  });

  it('blocks mismatched password confirmation before calling API', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    render(<AccountPanel username="alice" role="operator" />);
    fireEvent.change(screen.getByLabelText('Current Password'), { target: { value: 'current-password-123' } });
    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: 'new-password-one' } });
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: 'new-password-two' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Password' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('New passwords do not match.');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows invalid current password inline without logging out', async () => {
    const onSessionExpired = vi.fn();
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false,
      status: 401,
      json: async () => ({ error: 'invalid_credentials', message: 'Current password is invalid.' }),
    })));

    render(<AccountPanel username="alice" role="operator" onSessionExpired={onSessionExpired} />);
    fireEvent.change(screen.getByLabelText('Current Password'), { target: { value: 'wrong-password' } });
    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: 'valid-new-password-12' } });
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: 'valid-new-password-12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Password' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Current password is invalid.');
    expect(onSessionExpired).not.toHaveBeenCalled();
  });

  it('generates one-time recovery codes and clears them on dismiss', async () => {
    const sampleCodes = ['assay_rc_1111-2222-3333-4444', 'assay_rc_5555-6666-7777-8888'];
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ success: true, recovery_codes: sampleCodes, count: 2 }),
    })));

    render(<AccountPanel username="alice" role="operator" />);
    const pwdInput = screen.getByLabelText('Current Password to Generate Codes');
    fireEvent.change(pwdInput, { target: { value: 'current-password-123' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Recovery Codes' }));

    expect(await screen.findByText(/will not be shown again/i)).toBeVisible();
    expect(screen.getByText(sampleCodes[0])).toBeVisible();
    expect(pwdInput).toHaveValue('');

    fireEvent.click(screen.getByRole('button', { name: 'Hide codes', exact: true }));
    await waitFor(() => {
      expect(screen.queryByText(sampleCodes[0])).not.toBeInTheDocument();
    });
  });

  it('handles 429 retry-after and bootstrap 403 notices cleanly', async () => {
    let call = 0;
    vi.stubGlobal('fetch', vi.fn(async () => {
      call += 1;
      if (call === 1) {
        return {
          ok: false,
          status: 429,
          json: async () => ({ error: 'rate_limited', message: 'Too many failed password attempts.', retry_after: 45 }),
        };
      }
      return {
        ok: false,
        status: 403,
        json: async () => ({ error: 'forbidden', message: 'Bootstrap env account cannot change password.' }),
      };
    }));

    render(<AccountPanel username="admin" role="admin" />);
    fireEvent.change(screen.getByLabelText('Current Password'), { target: { value: 'pw-1234567890' } });
    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: 'new-pw-1234567890' } });
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: 'new-pw-1234567890' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Password' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Please wait 45 seconds before trying again.');

    fireEvent.change(screen.getByLabelText('Current Password to Generate Codes'), { target: { value: 'pw-1234567890' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Recovery Codes' }));
    expect(await screen.findByText('Bootstrap env account cannot change password.')).toBeVisible();
  });
});
