import React, { useEffect, useState } from 'react';
import {
  AlertCircle, Check, Copy, Download, Eye, EyeOff, KeyRound, Lock, ShieldCheck, X,
} from 'lucide-react';
import { apiJson } from '../../lib/api';
import { useRequestScope } from '../../lib/useRequestScope';

function formatAuthError(err) {
  const base = err?.message || 'Request failed.';
  if (err?.status === 429 && err?.retryAfter) {
    return `${base} Please wait ${err.retryAfter} seconds before trying again.`;
  }
  return base;
}

function isExpiredSessionError(err) {
  return err?.status === 401 && err?.code === 'unauthorized';
}

function formatTimestamp(value) {
  if (!value) return '';
  const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

export default function AccountPanel({
  username = '',
  role = null,
  tenantId = null,
  organization = '',
  onSessionExpired,
}) {
  const passwordRequest = useRequestScope();
  const codesRequest = useRequestScope();

  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showCurrent, setShowCurrent] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [changingPassword, setChangingPassword] = useState(false);
  const [passwordError, setPasswordError] = useState(null);
  const [passwordSuccess, setPasswordSuccess] = useState(null);

  const [codesCurrentPwd, setCodesCurrentPwd] = useState('');
  const [generatingCodes, setGeneratingCodes] = useState(false);
  const [codesError, setCodesError] = useState(null);
  const [recoveryCodes, setRecoveryCodes] = useState([]);
  const [copiedCodes, setCopiedCodes] = useState(false);

  useEffect(() => () => {
    passwordRequest.cancel();
    codesRequest.cancel();
    setRecoveryCodes([]);
  }, [passwordRequest, codesRequest]);

  const handlePasswordChange = async (e) => {
    e.preventDefault();
    if (changingPassword) return;
    setPasswordError(null);
    setPasswordSuccess(null);

    if (newPassword !== confirmPassword) {
      setPasswordError('New passwords do not match.');
      return;
    }

    const pending = passwordRequest.begin();
    setChangingPassword(true);
    try {
      const data = await apiJson('/api/v1/account/password', {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      if (!pending.isCurrent()) return;
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      const revoked = typeof data?.sessions_revoked === 'number' ? data.sessions_revoked : 0;
      const changedAt = data?.password_changed_at ? ` Updated ${formatTimestamp(data.password_changed_at)}.` : '';
      setPasswordSuccess(`Password updated. ${revoked} other session(s) signed out.${changedAt}`);
    } catch (err) {
      if (!pending.isCurrent() || err.name === 'AbortError') return;
      if (isExpiredSessionError(err)) {
        onSessionExpired?.('Your session expired. Sign in again.');
        return;
      }
      setPasswordError(formatAuthError(err));
    } finally {
      if (pending.isCurrent()) setChangingPassword(false);
    }
  };

  const handleGenerateCodes = async (e) => {
    e.preventDefault();
    if (generatingCodes) return;
    setCodesError(null);
    setCopiedCodes(false);

    const pending = codesRequest.begin();
    setGeneratingCodes(true);
    try {
      const data = await apiJson('/api/v1/account/recovery-codes', {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify({
          current_password: codesCurrentPwd,
        }),
      });
      if (!pending.isCurrent()) return;
      setCodesCurrentPwd('');
      setRecoveryCodes(Array.isArray(data?.recovery_codes) ? data.recovery_codes : []);
    } catch (err) {
      if (!pending.isCurrent() || err.name === 'AbortError') return;
      if (isExpiredSessionError(err)) {
        onSessionExpired?.('Your session expired. Sign in again.');
        return;
      }
      setCodesError(formatAuthError(err));
    } finally {
      if (pending.isCurrent()) setGeneratingCodes(false);
    }
  };

  const handleCopyCodes = async () => {
    if (!recoveryCodes.length) return;
    try {
      await navigator.clipboard.writeText(recoveryCodes.join('\n'));
      setCopiedCodes(true);
      setTimeout(() => setCopiedCodes(false), 2000);
    } catch {
      setCodesError('Could not copy recovery codes. Use Download .txt instead.');
    }
  };

  const handleDownloadCodes = () => {
    if (!recoveryCodes.length) return;
    const safeName = (username || 'account').replace(/[^a-zA-Z0-9._-]+/g, '-');
    const blob = new Blob([`${recoveryCodes.join('\n')}\n`], { type: 'text/plain;charset=utf-8' });
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `assay-recovery-codes-${safeName}.txt`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => window.URL.revokeObjectURL(url), 0);
  };

  const clearRecoveryCodes = () => {
    setRecoveryCodes([]);
    setCopiedCodes(false);
  };

  return (
    <div className="flex-1 max-w-4xl w-full mx-auto px-6 py-8 space-y-6">
      <section aria-label="Account summary" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-3">
        <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
          <ShieldCheck className="w-4 h-4" /> Account Summary
        </h3>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
          <dt className="text-[#44403C]">Username</dt>
          <dd className="font-mono font-semibold text-[#1C1917]">{username || '—'}</dd>
          <dt className="text-[#44403C]">Role</dt>
          <dd className="font-mono text-[#1C1917]">{role || 'operator'}</dd>
          {organization && (
            <>
              <dt className="text-[#44403C]">Organization</dt>
              <dd className="text-[#1C1917]">{organization}</dd>
            </>
          )}
          {tenantId && (
            <>
              <dt className="text-[#44403C]">Tenant ID</dt>
              <dd className="font-mono text-[#1C1917]">{tenantId}</dd>
            </>
          )}
        </dl>
      </section>

      <section aria-label="Change password" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-4">
        <div className="space-y-1">
          <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
            <Lock className="w-4 h-4" /> Change Password
          </h3>
          <p className="text-xs text-[#44403C]">
            Minimum 12 characters. Spaces are preserved exactly as entered.
          </p>
        </div>

        {passwordError && (
          <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{passwordError}</span>
          </div>
        )}

        {passwordSuccess && (
          <div role="status" className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs flex items-start gap-2">
            <Check className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{passwordSuccess}</span>
          </div>
        )}

        <form onSubmit={handlePasswordChange} className="space-y-3 text-xs">
          <div className="space-y-1">
            <label htmlFor="acct-current-password" className="block font-medium text-[#1C1917]">
              Current Password
            </label>
            <div className="relative">
              <input
                id="acct-current-password"
                type={showCurrent ? 'text' : 'password'}
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-3 py-2 pr-10 text-xs font-mono text-[#1C1917]"
              />
              <button
                type="button"
                aria-label={showCurrent ? 'Hide current password' : 'Show current password'}
                onClick={() => setShowCurrent((prev) => !prev)}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 text-[#44403C] hover:text-[#1C1917]"
              >
                {showCurrent ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label htmlFor="acct-new-password" className="block font-medium text-[#1C1917]">
                New Password
              </label>
              <div className="relative">
                <input
                  id="acct-new-password"
                  type={showNew ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  required
                  className="w-full rounded-lg border border-[#D4D1C7] bg-white px-3 py-2 pr-10 text-xs font-mono text-[#1C1917]"
                />
                <button
                  type="button"
                  aria-label={showNew ? 'Hide new password' : 'Show new password'}
                  onClick={() => setShowNew((prev) => !prev)}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 text-[#44403C] hover:text-[#1C1917]"
                >
                  {showNew ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <label htmlFor="acct-confirm-password" className="block font-medium text-[#1C1917]">
                Confirm New Password
              </label>
              <input
                id="acct-confirm-password"
                type={showNew ? 'text' : 'password'}
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                required
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-3 py-2 text-xs font-mono text-[#1C1917]"
              />
            </div>
          </div>

          <div className="pt-1">
            <button
              type="submit"
              disabled={changingPassword}
              className="px-4 py-2 rounded-lg bg-[#1C1917] text-white font-semibold disabled:opacity-50"
            >
              {changingPassword ? 'Updating…' : 'Update Password'}
            </button>
          </div>
        </form>
      </section>

      <section aria-label="Recovery codes" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-4">
        <div className="space-y-1">
          <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
            <KeyRound className="w-4 h-4" /> One-Time Recovery Codes
          </h3>
          <p className="text-xs text-[#44403C]">
            Generate 8 single-use codes for offline account recovery. Generating a new set replaces any previous unused codes.
          </p>
        </div>

        {codesError && (
          <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{codesError}</span>
          </div>
        )}

        {recoveryCodes.length > 0 && (
          <div role="status" className="p-4 rounded-xl bg-amber-50 border border-amber-300 space-y-3 text-xs text-amber-950">
            <div className="flex items-start justify-between gap-2">
              <strong>Save these recovery codes now — they will not be shown again.</strong>
              <button
                type="button"
                aria-label="Dismiss recovery codes"
                onClick={clearRecoveryCodes}
                className="p-0.5 hover:text-[#1C1917]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              {recoveryCodes.map((code) => (
                <code
                  key={code}
                  className="px-2.5 py-1.5 rounded bg-white border border-amber-300 font-mono text-[11px] break-all"
                >
                  {code}
                </code>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleCopyCodes}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-[#1C1917] text-white font-medium"
              >
                {copiedCodes ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                <span>{copiedCodes ? 'Copied' : 'Copy all'}</span>
              </button>
              <button
                type="button"
                onClick={handleDownloadCodes}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded border border-amber-400 bg-white text-[#1C1917] font-medium hover:bg-amber-100"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Download .txt</span>
              </button>
              <button
                type="button"
                onClick={clearRecoveryCodes}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded border border-[#D4D1C7] bg-white text-[#44403C] font-medium hover:text-[#1C1917]"
              >
                Hide codes
              </button>
            </div>
          </div>
        )}

        <form onSubmit={handleGenerateCodes} className="flex flex-wrap items-end gap-3 text-xs">
          <div className="flex-1 min-w-[220px] space-y-1">
            <label htmlFor="codes-current-password" className="block font-medium text-[#1C1917]">
              Current Password to Generate Codes
            </label>
            <input
              id="codes-current-password"
              type="password"
              autoComplete="current-password"
              value={codesCurrentPwd}
              onChange={(e) => setCodesCurrentPwd(e.target.value)}
              required
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-3 py-2 text-xs font-mono text-[#1C1917]"
            />
          </div>
          <button
            type="submit"
            disabled={generatingCodes}
            className="px-4 py-2 rounded-lg bg-[#1C1917] text-white font-semibold disabled:opacity-50"
          >
            {generatingCodes ? 'Generating…' : 'Generate Recovery Codes'}
          </button>
        </form>
      </section>
    </div>
  );
}
