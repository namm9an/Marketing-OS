import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle, Check, Copy, Eye, EyeOff, KeyRound, RefreshCw, Shield, Unlock, UserPlus, Users, X,
} from 'lucide-react';
import { apiJson } from '../../lib/api';
import { useRequestScope } from '../../lib/useRequestScope';

const ROLES = ['viewer', 'operator', 'cmo_reviewer', 'admin'];
const TTL_OPTIONS = [
  { label: '15 min', value: 900 },
  { label: '30 min', value: 1800 },
  { label: '1 hour', value: 3600 },
  { label: '24 hours', value: 86400 },
];

function isExpiredSessionError(err) {
  return err?.status === 401 && err?.code === 'unauthorized';
}

function formatTimestamp(value) {
  if (!value) return 'Never';
  const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

export default function UsersAdminPanel({
  role = null,
  currentUsername = '',
  tenantId = null,
  organization = '',
  onSessionExpired,
}) {
  const usersRequest = useRequestScope();
  const isAdmin = role === 'admin';
  const onSessionExpiredRef = useRef(onSessionExpired);
  onSessionExpiredRef.current = onSessionExpired;

  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [usersVersion, setUsersVersion] = useState(0);

  const [newUsername, setNewUsername] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newRole, setNewRole] = useState('operator');
  const [newEmail, setNewEmail] = useState('');
  const [newActive, setNewActive] = useState(true);
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState(null);
  const [createNotice, setCreateNotice] = useState(null);

  const [resetTtl, setResetTtl] = useState(1800);
  const [issuedReset, setIssuedReset] = useState(null);
  const [copiedToken, setCopiedToken] = useState(false);
  const [editingEmailUserId, setEditingEmailUserId] = useState(null);
  const [emailDraft, setEmailDraft] = useState('');
  const [busyUserId, setBusyUserId] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [actionNotice, setActionNotice] = useState(null);

  useEffect(() => () => {
    usersRequest.cancel();
    setIssuedReset(null);
  }, [usersRequest]);

  useEffect(() => {
    if (!isAdmin) return;
    const pending = usersRequest.begin();
    setLoading(true);
    setLoadError(null);
    apiJson('/api/v1/users', { signal: pending.signal })
      .then((data) => {
        if (pending.isCurrent()) {
          setUsers(Array.isArray(data?.users) ? data.users : []);
        }
      })
      .catch((err) => {
        if (!pending.isCurrent() || err.name === 'AbortError') return;
        if (isExpiredSessionError(err)) {
          onSessionExpiredRef.current?.('Your session expired. Sign in again.');
          return;
        }
        setLoadError(err.message);
      })
      .finally(() => {
        if (pending.isCurrent()) setLoading(false);
      });
    return usersRequest.cancel;
  }, [isAdmin, usersRequest, usersVersion]);

  const handleCopyToken = async () => {
    if (!issuedReset?.reset_token) return;
    try {
      await navigator.clipboard.writeText(issuedReset.reset_token);
      setCopiedToken(true);
      setTimeout(() => setCopiedToken(false), 2000);
    } catch {
      setActionError('Could not copy reset token. Select and copy it manually.');
    }
  };

  const handleCreateUser = async (e) => {
    e.preventDefault();
    if (creating || !isAdmin) return;
    setCreateError(null);
    setCreateNotice(null);

    const trimmedUsername = newUsername.trim();
    if (!trimmedUsername) {
      setCreateError('Username is required.');
      return;
    }

    const payload = {
      username: trimmedUsername,
      password: newPassword,
      role: newRole,
      is_active: newActive,
    };
    const trimmedEmail = newEmail.trim();
    if (trimmedEmail) payload.email = trimmedEmail;

    setCreating(true);
    try {
      const data = await apiJson('/api/v1/users', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setNewUsername('');
      setNewPassword('');
      setNewEmail('');
      setNewRole('operator');
      setNewActive(true);
      setShowNewPassword(false);
      setCreateNotice(`Created user ${data?.user?.username || trimmedUsername}.`);
      setUsersVersion((v) => v + 1);
    } catch (err) {
      if (isExpiredSessionError(err)) {
        onSessionExpired?.('Your session expired. Sign in again.');
        return;
      }
      setCreateError(err.message);
    } finally {
      setCreating(false);
    }
  };

  const runUserAction = async (userId, fn) => {
    setActionError(null);
    setActionNotice(null);
    setBusyUserId(userId);
    try {
      await fn();
    } catch (err) {
      if (isExpiredSessionError(err)) {
        onSessionExpired?.('Your session expired. Sign in again.');
        return;
      }
      setActionError(err.message);
    } finally {
      setBusyUserId(null);
    }
  };

  const handleRoleChange = (user, nextRole) => {
    if (nextRole === user.role) return;
    runUserAction(user.id, async () => {
      await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ role: nextRole }),
      });
      setActionNotice(`Updated role for ${user.username} to ${nextRole}.`);
      setUsersVersion((v) => v + 1);
    });
  };

  const handleSaveEmail = (user) => {
    const cleaned = emailDraft.trim();
    runUserAction(user.id, async () => {
      await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ email: cleaned || null }),
      });
      setEditingEmailUserId(null);
      setEmailDraft('');
      setActionNotice(cleaned ? `Updated email for ${user.username}.` : `Cleared email for ${user.username}.`);
      setUsersVersion((v) => v + 1);
    });
  };

  const handleToggleActive = (user) => {
    const nextActive = !user.is_active;
    runUserAction(user.id, async () => {
      await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ is_active: nextActive }),
      });
      setActionNotice(`${nextActive ? 'Reactivated' : 'Deactivated'} ${user.username}.`);
      setUsersVersion((v) => v + 1);
    });
  };

  const handleIssueResetToken = (user) => {
    setCopiedToken(false);
    runUserAction(user.id, async () => {
      const data = await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}/reset-token`, {
        method: 'POST',
        body: JSON.stringify({ ttl_seconds: Number(resetTtl) }),
      });
      setIssuedReset({ ...data, username: user.username });
      setActionNotice(`Issued password reset token for ${user.username}.`);
    });
  };

  const handleUnlock = (user) => {
    runUserAction(user.id, async () => {
      await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}/unlock`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      setActionNotice(`Cleared login lockout for ${user.username}.`);
      setUsersVersion((v) => v + 1);
    });
  };

  const handleRevokeSessions = (user) => {
    runUserAction(user.id, async () => {
      const data = await apiJson(`/api/v1/users/${encodeURIComponent(user.id)}/revoke-sessions`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      if (user.username === currentUsername) {
        onSessionExpired?.('All sessions for your account were revoked. Sign in again.');
        return;
      }
      const revoked = typeof data?.sessions_revoked === 'number' ? data.sessions_revoked : 0;
      setActionNotice(`Revoked ${revoked} session(s) for ${user.username}.`);
    });
  };

  if (!isAdmin) {
    return (
      <div className="flex-1 max-w-5xl w-full mx-auto px-6 py-8">
        <div className="p-5 rounded-2xl bg-[#F7F5F0] border border-[#E0DACE] text-xs text-[#44403C] flex items-center gap-2">
          <Shield className="w-4 h-4 shrink-0" />
          <span>User management requires the <strong>admin</strong> role.</span>
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 max-w-5xl w-full mx-auto px-6 py-8 space-y-6">
      {issuedReset?.reset_token && (
        <div role="status" className="p-4 rounded-2xl bg-amber-50 border border-amber-300 space-y-2 text-xs text-amber-950">
          <div className="flex items-start justify-between gap-2">
            <div>
              <strong>Save this password reset token now — it will not be shown again.</strong>
              <p className="text-[11px] mt-0.5">
                Target user: <span className="font-mono font-semibold">{issuedReset.username}</span>
                {issuedReset.expires_at ? ` · Expires ${formatTimestamp(issuedReset.expires_at)}` : ''}
              </p>
            </div>
            <button
              type="button"
              aria-label="Dismiss reset token"
              onClick={() => {
                setIssuedReset(null);
                setCopiedToken(false);
              }}
              className="p-0.5 hover:text-[#1C1917]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="px-2.5 py-1.5 rounded bg-white border border-amber-300 font-mono text-[11px] break-all">
              {issuedReset.reset_token}
            </code>
            <button
              type="button"
              onClick={handleCopyToken}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-[#1C1917] text-white font-medium"
            >
              {copiedToken ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              <span>{copiedToken ? 'Copied' : 'Copy token'}</span>
            </button>
          </div>
        </div>
      )}

      <section aria-label="Create user" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
            <UserPlus className="w-4 h-4" /> Create Tenant User
          </h3>
          {(organization || tenantId) && (
            <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-[#F2EEE7] border border-[#E0DACE] text-[#44403C]">
              {organization || tenantId}
            </span>
          )}
        </div>

        {createError && (
          <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{createError}</span>
          </div>
        )}

        {createNotice && (
          <div role="status" className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs flex items-start gap-2">
            <Check className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{createNotice}</span>
          </div>
        )}

        <form onSubmit={handleCreateUser} className="p-4 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] space-y-3 text-xs">
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="space-y-1">
              <label htmlFor="admin-new-username" className="block font-medium text-[#1C1917]">Username</label>
              <input
                id="admin-new-username"
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
                required
                placeholder="jane.doe"
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs font-mono text-[#1C1917]"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="admin-new-password" className="block font-medium text-[#1C1917]">Initial Password</label>
              <div className="relative">
                <input
                  id="admin-new-password"
                  type={showNewPassword ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  required
                  placeholder="Min 12 characters"
                  className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 pr-8 text-xs font-mono text-[#1C1917]"
                />
                <button
                  type="button"
                  aria-label={showNewPassword ? 'Hide initial password' : 'Show initial password'}
                  onClick={() => setShowNewPassword((prev) => !prev)}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-[#44403C] hover:text-[#1C1917]"
                >
                  {showNewPassword ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <label htmlFor="admin-new-role" className="block font-medium text-[#1C1917]">Role</label>
              <select
                id="admin-new-role"
                value={newRole}
                onChange={(e) => setNewRole(e.target.value)}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]"
              >
                {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
            </div>

            <div className="space-y-1">
              <label htmlFor="admin-new-email" className="block font-medium text-[#1C1917]">Email (optional)</label>
              <input
                id="admin-new-email"
                type="email"
                value={newEmail}
                onChange={(e) => setNewEmail(e.target.value)}
                placeholder="name@company.com"
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <label htmlFor="admin-new-active" className="inline-flex items-center gap-2 cursor-pointer">
              <input
                id="admin-new-active"
                type="checkbox"
                checked={newActive}
                onChange={(e) => setNewActive(e.target.checked)}
              />
              <span className="font-medium text-[#1C1917]">Active</span>
            </label>
            <button
              type="submit"
              disabled={creating}
              className="px-3.5 py-1.5 rounded-lg bg-[#1C1917] text-white font-semibold disabled:opacity-50"
            >
              {creating ? 'Creating…' : 'Create User'}
            </button>
          </div>
        </form>
      </section>

      <section aria-label="Tenant users" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
            <Users className="w-4 h-4" /> Tenant Users ({users.length})
          </h3>
          <div className="flex flex-wrap items-center gap-3 text-xs">
            <div className="flex items-center gap-1.5">
              <label htmlFor="admin-reset-ttl" className="text-[#44403C]">Reset TTL</label>
              <select
                id="admin-reset-ttl"
                value={resetTtl}
                onChange={(e) => setResetTtl(Number(e.target.value))}
                className="rounded-lg border border-[#D4D1C7] bg-white px-2 py-1 text-xs text-[#1C1917]"
              >
                {TTL_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            <button
              type="button"
              onClick={() => setUsersVersion((v) => v + 1)}
              className="inline-flex items-center gap-1 text-[11px] text-[#44403C] hover:text-[#1C1917] underline"
            >
              <RefreshCw className="w-3 h-3" /> Refresh
            </button>
          </div>
        </div>

        {actionError && (
          <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{actionError}</span>
          </div>
        )}

        {actionNotice && (
          <div role="status" className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs flex items-start gap-2">
            <Check className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{actionNotice}</span>
          </div>
        )}

        {loadError && (
          <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{loadError}</span>
          </div>
        )}

        {loading && <p role="status" className="text-xs text-[#44403C]">Loading users…</p>}

        {!loading && users.length === 0 ? (
          <p className="text-xs text-[#44403C]">No database users found for this tenant.</p>
        ) : (
          <div className="space-y-3">
            {users.map((u) => {
              const isSelf = u.username === currentUsername;
              const isBusy = busyUserId === u.id;
              const isEditingEmail = editingEmailUserId === u.id;

              return (
                <div
                  key={u.id}
                  className="p-4 rounded-xl bg-[#F7F5F0]/70 border border-[#E0DACE] space-y-3 text-xs"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono font-semibold text-[#1C1917]">{u.username}</span>
                        {isSelf && (
                          <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[#F2EEE7] border border-[#E0DACE] text-[#44403C]">
                            you
                          </span>
                        )}
                        <span className={`font-mono text-[10px] px-1.5 py-0.5 rounded border ${
                          u.is_active
                            ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                            : 'bg-neutral-100 text-neutral-600 border-neutral-300'
                        }`}>
                          {u.is_active ? 'active' : 'inactive'}
                        </span>
                        {Boolean(u.locked) && (
                          <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-red-50 text-red-800 border border-red-200 font-semibold">
                            locked
                          </span>
                        )}
                      </div>

                      {isEditingEmail ? (
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                          <input
                            type="email"
                            aria-label={`Email for ${u.username}`}
                            value={emailDraft}
                            onChange={(e) => setEmailDraft(e.target.value)}
                            placeholder="name@company.com"
                            className="rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1 text-xs text-[#1C1917]"
                          />
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleSaveEmail(u)}
                            className="px-2.5 py-1 rounded-lg bg-[#1C1917] text-white font-medium disabled:opacity-50"
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingEmailUserId(null);
                              setEmailDraft('');
                            }}
                            className="px-2.5 py-1 rounded-lg border border-[#D4D1C7] bg-white text-[#44403C]"
                          >
                            Cancel
                          </button>
                        </div>
                      ) : (
                        <div className="text-[11px] text-[#44403C] flex flex-wrap items-center gap-x-3 gap-y-1">
                          <span>{u.email || 'No email'}</span>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => {
                              setEditingEmailUserId(u.id);
                              setEmailDraft(u.email || '');
                            }}
                            className="underline hover:text-[#1C1917] disabled:opacity-50"
                          >
                            Edit email
                          </button>
                          <span className="font-mono">
                            Password changed: {formatTimestamp(u.password_changed_at)}
                          </span>
                        </div>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      <select
                        aria-label={`Role for ${u.username}`}
                        value={u.role}
                        disabled={isBusy}
                        onChange={(e) => handleRoleChange(u, e.target.value)}
                        className="rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1 text-xs text-[#1C1917] disabled:opacity-50"
                      >
                        {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                      </select>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-[#E0DACE]">
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleToggleActive(u)}
                      className="px-3 py-1 rounded-lg border border-[#D4D1C7] bg-white text-[#1C1917] hover:bg-[#F2EEE7] text-[11px] font-medium disabled:opacity-50"
                    >
                      {u.is_active ? 'Deactivate' : 'Reactivate'}
                    </button>
                    <button
                      type="button"
                      disabled={isBusy || !u.is_active}
                      onClick={() => handleIssueResetToken(u)}
                      className="inline-flex items-center gap-1 px-3 py-1 rounded-lg border border-[#D4D1C7] bg-white text-[#1C1917] hover:bg-[#F2EEE7] text-[11px] font-medium disabled:opacity-50"
                    >
                      <KeyRound className="w-3 h-3" /> Reset token
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleUnlock(u)}
                      className={`inline-flex items-center gap-1 px-3 py-1 rounded-lg border text-[11px] font-medium disabled:opacity-50 ${
                        u.locked
                          ? 'border-amber-400 bg-amber-50 text-amber-950 hover:bg-amber-100'
                          : 'border-[#D4D1C7] bg-white text-[#1C1917] hover:bg-[#F2EEE7]'
                      }`}
                    >
                      <Unlock className="w-3 h-3" /> Unlock
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleRevokeSessions(u)}
                      className="px-3 py-1 rounded-lg border border-red-300 bg-white text-red-800 hover:bg-red-50 text-[11px] font-medium disabled:opacity-50"
                    >
                      Revoke sessions
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
