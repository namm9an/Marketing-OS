import React, { useEffect, useState } from 'react';
import {
  Activity, AlertCircle, Check, Copy, ExternalLink, KeyRound, RefreshCw, Shield, X,
} from 'lucide-react';
import { apiJson } from '../../lib/api';
import { useRequestScope } from '../../lib/useRequestScope';

const ALL_SCOPES = ['read', 'execute_ai', 'review_decision', 'manage_users'];
const ROLES = ['viewer', 'operator', 'cmo_reviewer', 'admin'];

export default function IntegrationsPanel({ role = null, tenantId = null, organization = '' }) {
  const readyRequest = useRequestScope();
  const cardRequest = useRequestScope();
  const keysRequest = useRequestScope();

  const [readiness, setReadiness] = useState(null);
  const [readinessError, setReadinessError] = useState(null);
  const [agentCard, setAgentCard] = useState(null);
  const [agentCardError, setAgentCardError] = useState(null);
  const [statusVersion, setStatusVersion] = useState(0);

  const isAdmin = role === 'admin';
  const [keys, setKeys] = useState([]);
  const [keysLoading, setKeysLoading] = useState(false);
  const [keysError, setKeysError] = useState(null);
  const [keysVersion, setKeysVersion] = useState(0);

  const [name, setName] = useState('');
  const [keyRole, setKeyRole] = useState('operator');
  const [scopes, setScopes] = useState(['read', 'execute_ai']);
  const [dailyLimit, setDailyLimit] = useState('');
  const [burstLimit, setBurstLimit] = useState('');
  const [expiresSeconds, setExpiresSeconds] = useState('');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState(null);
  const [createdKey, setCreatedKey] = useState(null);
  const [copiedKey, setCopiedKey] = useState(null);

  useEffect(() => {
    const rPending = readyRequest.begin();
    setReadinessError(null);
    apiJson('/readyz', { signal: rPending.signal })
      .then((data) => { if (rPending.isCurrent()) setReadiness(data); })
      .catch((err) => { if (rPending.isCurrent() && err.name !== 'AbortError') setReadinessError(err.message); });

    const cPending = cardRequest.begin();
    setAgentCardError(null);
    apiJson('/.well-known/agent.json', { signal: cPending.signal })
      .then((data) => { if (cPending.isCurrent()) setAgentCard(data); })
      .catch((err) => { if (cPending.isCurrent() && err.name !== 'AbortError') setAgentCardError(err.message); });

    return () => {
      readyRequest.cancel();
      cardRequest.cancel();
    };
  }, [readyRequest, cardRequest, statusVersion]);

  useEffect(() => {
    if (!isAdmin) return;
    const pending = keysRequest.begin();
    setKeysLoading(true);
    setKeysError(null);
    apiJson('/api/v1/m2m/keys', { signal: pending.signal })
      .then((data) => { if (pending.isCurrent()) setKeys(Array.isArray(data?.keys) ? data.keys : []); })
      .catch((err) => { if (pending.isCurrent() && err.name !== 'AbortError') setKeysError(err.message); })
      .finally(() => { if (pending.isCurrent()) setKeysLoading(false); });
    return keysRequest.cancel;
  }, [isAdmin, keysRequest, keysVersion]);

  const toggleScope = (scope) => {
    setScopes((prev) => (prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]));
  };

  const copyText = async (value, id) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(id);
      setTimeout(() => setCopiedKey(null), 2000);
    } catch {
      // Clipboard API may be blocked in headless contexts.
    }
  };

  const handleCreateKey = async (e) => {
    e.preventDefault();
    if (creating || !isAdmin) return;
    if (!name.trim()) {
      setCreateError('Key name is required.');
      return;
    }
    if (scopes.length === 0) {
      setCreateError('Select at least one scope.');
      return;
    }
    const payload = { name: name.trim(), role: keyRole, scopes };
    if (dailyLimit.trim() !== '') payload.daily_limit = Number(dailyLimit);
    if (burstLimit.trim() !== '') payload.burst_limit = Number(burstLimit);
    if (expiresSeconds.trim() !== '') payload.expires_in_seconds = Number(expiresSeconds);

    setCreating(true);
    setCreateError(null);
    try {
      const data = await apiJson('/api/v1/m2m/keys', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setCreatedKey(data.key);
      setName('');
      setDailyLimit('');
      setBurstLimit('');
      setExpiresSeconds('');
      setKeysVersion((v) => v + 1);
    } catch (err) {
      setCreateError(err.message);
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (keyId) => {
    setKeysError(null);
    try {
      await apiJson(`/api/v1/m2m/keys/${encodeURIComponent(keyId)}`, { method: 'DELETE' });
      setKeysVersion((v) => v + 1);
    } catch (err) {
      setKeysError(err.message);
    }
  };

  return (
    <div className="flex-1 max-w-5xl w-full mx-auto px-6 py-8 space-y-6">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <section aria-label="System readiness" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
              <Activity className="w-4 h-4" /> System Readiness
            </h3>
            <button
              type="button"
              onClick={() => setStatusVersion((v) => v + 1)}
              className="inline-flex items-center gap-1 text-[11px] text-[#44403C] hover:text-[#1C1917] underline"
            >
              <RefreshCw className="w-3 h-3" /> Refresh
            </button>
          </div>
          {readinessError && (
            <p role="alert" className="text-xs text-red-700">{readinessError}</p>
          )}
          {readiness ? (
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
              <dt className="text-[#44403C]">Status</dt>
              <dd className="font-mono font-semibold text-[#1C1917]">{readiness.status}</dd>
              <dt className="text-[#44403C]">Database</dt>
              <dd className="font-mono text-[#1C1917]">{readiness.database}</dd>
              <dt className="text-[#44403C]">Redis</dt>
              <dd className="font-mono text-[#1C1917]">{readiness.redis || 'Not configured'}</dd>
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
          ) : !readinessError && (
            <p role="status" className="text-xs text-[#44403C]">Checking readiness…</p>
          )}
        </section>

        <section aria-label="Protocol endpoints" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-3">
          <h3 className="text-sm font-semibold text-[#1C1917]">OpenAPI 3.1, MCP &amp; A2A</h3>
          <ul className="space-y-2 text-xs">
            <li className="flex items-center justify-between gap-2">
              <span>OpenAPI 3.1 Docs</span>
              <a href="/api/v1/docs" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-mono text-[#1C1917] underline">
                /api/v1/docs <ExternalLink className="w-3 h-3" />
              </a>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span>OpenAPI 3.1 JSON</span>
              <a href="/api/v1/openapi.json" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-mono text-[#1C1917] underline">
                /api/v1/openapi.json <ExternalLink className="w-3 h-3" />
              </a>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span>A2A Agent Card</span>
              <a href="/.well-known/agent.json" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-mono text-[#1C1917] underline">
                /.well-known/agent.json <ExternalLink className="w-3 h-3" />
              </a>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span>MCP Streamable HTTP</span>
              <button type="button" onClick={() => copyText('/mcp', 'mcp')} className="inline-flex items-center gap-1 font-mono text-[#1C1917] underline">
                {copiedKey === 'mcp' ? <Check className="w-3 h-3 text-emerald-700" /> : <Copy className="w-3 h-3" />} /mcp
              </button>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span>A2A JSON-RPC</span>
              <button type="button" onClick={() => copyText('/a2a', 'a2a')} className="inline-flex items-center gap-1 font-mono text-[#1C1917] underline">
                {copiedKey === 'a2a' ? <Check className="w-3 h-3 text-emerald-700" /> : <Copy className="w-3 h-3" />} /a2a
              </button>
            </li>
          </ul>
        </section>
      </div>

      <section aria-label="A2A Agent Card skills" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[#1C1917]">Published A2A Skills</h3>
          {agentCard?.protocolVersion && (
            <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-[#F2EEE7] border border-[#E0DACE] text-[#44403C]">
              {agentCard.name} · v{agentCard.version} · proto {agentCard.protocolVersion}
            </span>
          )}
        </div>
        {agentCardError && <p role="alert" className="text-xs text-red-700">{agentCardError}</p>}
        {agentCard?.skills?.length > 0 ? (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {agentCard.skills.map((skill) => (
              <div key={skill.id} className="p-3 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] space-y-1 text-xs">
                <div className="font-semibold text-[#1C1917]">{skill.name}</div>
                <div className="font-mono text-[10px] text-[#44403C]">{skill.id}</div>
                <p className="text-[11px] text-[#44403C] leading-relaxed">{skill.description}</p>
              </div>
            ))}
          </div>
        ) : !agentCardError && (
          <p role="status" className="text-xs text-[#44403C]">Loading agent card…</p>
        )}
      </section>

      <section aria-label="M2M API keys" className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-4">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[#1C1917] flex items-center gap-1.5">
            <KeyRound className="w-4 h-4" /> Machine-to-Machine API Keys
          </h3>
          {role && (
            <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-[#F2EEE7] border border-[#E0DACE] text-[#44403C]">
              Role: {role}
            </span>
          )}
        </div>

        {!isAdmin ? (
          <div className="p-4 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] text-xs text-[#44403C] flex items-center gap-2">
            <Shield className="w-4 h-4 shrink-0" />
            <span>M2M API key management requires the <strong>admin</strong> role.</span>
          </div>
        ) : (
          <>
            {createdKey?.api_key && (
              <div role="status" className="p-4 rounded-xl bg-amber-50 border border-amber-300 space-y-2 text-xs text-amber-950">
                <div className="flex items-start justify-between gap-2">
                  <strong>Save this API key now — it will not be shown again.</strong>
                  <button type="button" aria-label="Dismiss new key" onClick={() => setCreatedKey(null)} className="p-0.5 hover:text-[#1C1917]">
                    <X className="w-4 h-4" />
                  </button>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <code className="px-2.5 py-1.5 rounded bg-white border border-amber-300 font-mono text-[11px] break-all">
                    {createdKey.api_key}
                  </code>
                  <button
                    type="button"
                    onClick={() => copyText(createdKey.api_key, 'new-key')}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-[#1C1917] text-white font-medium"
                  >
                    {copiedKey === 'new-key' ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                    <span>{copiedKey === 'new-key' ? 'Copied' : 'Copy key'}</span>
                  </button>
                </div>
              </div>
            )}

            <form onSubmit={handleCreateKey} className="p-4 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] space-y-3 text-xs">
              <div className="font-semibold text-[#1C1917]">Create Scoped API Key</div>
              {createError && (
                <div role="alert" className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-red-800 flex items-center gap-1.5">
                  <AlertCircle className="w-3.5 h-3.5 shrink-0" /> {createError}
                </div>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
                <div className="space-y-1">
                  <label htmlFor="m2m-name" className="block font-medium text-[#1C1917]">Key Name</label>
                  <input id="m2m-name" value={name} onChange={(e) => setName(e.target.value)} required placeholder="ci-agent-client"
                    className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" />
                </div>
                <div className="space-y-1">
                  <label htmlFor="m2m-role" className="block font-medium text-[#1C1917]">Role</label>
                  <select id="m2m-role" value={keyRole} onChange={(e) => setKeyRole(e.target.value)}
                    className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]">
                    {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                  </select>
                </div>
                <div className="space-y-1">
                  <label htmlFor="m2m-daily" className="block font-medium text-[#1C1917]">Daily Limit (opt)</label>
                  <input id="m2m-daily" type="number" min={1} max={100000} value={dailyLimit} onChange={(e) => setDailyLimit(e.target.value)}
                    className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" />
                </div>
                <div className="space-y-1">
                  <label htmlFor="m2m-burst" className="block font-medium text-[#1C1917]">Burst / min (opt)</label>
                  <input id="m2m-burst" type="number" min={1} max={10000} value={burstLimit} onChange={(e) => setBurstLimit(e.target.value)}
                    className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" />
                </div>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="font-medium text-[#1C1917]">Scopes:</span>
                  {ALL_SCOPES.map((scope) => (
                    <label key={scope} className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input type="checkbox" checked={scopes.includes(scope)} onChange={() => toggleScope(scope)} />
                      <span className="font-mono text-[11px]">{scope}</span>
                    </label>
                  ))}
                </div>
                <div className="flex items-center gap-2">
                  <label htmlFor="m2m-expires" className="sr-only">Expires in seconds</label>
                  <input
                    id="m2m-expires"
                    type="number"
                    min={1}
                    placeholder="TTL seconds (opt)"
                    value={expiresSeconds}
                    onChange={(e) => setExpiresSeconds(e.target.value)}
                    className="w-36 rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]"
                  />
                  <button
                    type="submit"
                    disabled={creating}
                    className="px-3.5 py-1.5 rounded-lg bg-[#1C1917] text-white font-semibold disabled:opacity-50"
                  >
                    {creating ? 'Creating…' : 'Create Key'}
                  </button>
                </div>
              </div>
            </form>

            {keysLoading && <p role="status" className="text-xs text-[#44403C]">Loading API keys…</p>}
            {keysError && <p role="alert" className="text-xs text-red-700">{keysError}</p>}

            {!keysLoading && keys.length === 0 ? (
              <p className="text-xs text-[#44403C]">No M2M API keys provisioned for this tenant yet.</p>
            ) : (
              <div className="space-y-2">
                {keys.map((k) => {
                  const isActive = k.active !== undefined ? Boolean(k.active) : !k.revoked_at;
                  return (
                    <div key={k.id} className="p-3 rounded-xl bg-white border border-[#E0DACE] flex flex-wrap items-center justify-between gap-3 text-xs">
                      <div className="space-y-0.5 min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold text-[#1C1917]">{k.name}</span>
                          <code className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[#F2EEE7] text-[#44403C]">{k.key_prefix}…</code>
                          <span className={`font-mono text-[10px] px-1.5 py-0.5 rounded border ${
                            isActive
                              ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                              : 'bg-neutral-100 text-neutral-600 border-neutral-300'
                          }`}>
                            {isActive ? 'active' : 'revoked'}
                          </span>
                        </div>
                        <div className="text-[11px] text-[#44403C] font-mono">
                          role={k.role} · scopes={(k.scopes || []).join(',')} · daily={k.daily_limit} · burst={k.burst_limit}
                        </div>
                      </div>
                      {isActive && (
                        <button
                          type="button"
                          onClick={() => handleRevoke(k.id)}
                          className="px-3 py-1 rounded-lg border border-red-300 text-red-800 hover:bg-red-50 text-[11px] font-medium"
                        >
                          Revoke
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
