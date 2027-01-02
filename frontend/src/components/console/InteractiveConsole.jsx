import React, { useState, useEffect, useMemo, useRef } from 'react';
import {
  Sparkles, Copy, Check, FileText, AlertCircle, LogOut,
  History, Database, User, Lock, ArrowRight,
  Eye, EyeOff, Menu, X, ShieldCheck, Network, Printer, RefreshCw, MessageSquare,
  PenTool, Plug, Building2, AlertTriangle, KeyRound, Users,
} from 'lucide-react';
import CompetitorNetwork from '../CompetitorNetwork';
import ChatPanel from '../ChatPanel';
import SavedConversation from './SavedConversation';
import DecisionReview from './DecisionReview';
import ContentStudio from './ContentStudio';
import ContentDeliverableView from './ContentDeliverableView';
import IntegrationsPanel from './IntegrationsPanel';
import AccountPanel from './AccountPanel';
import UsersAdminPanel from './UsersAdminPanel';
import { restoreSavedDecision, newRunRecord } from '../../lib/savedDecisions';
import { apiJson, csrfHeaders } from '../../lib/api';
import { AGENTS } from '../../lib/agents';
import ExecutionDetails from '../ExecutionDetails';
import { useRequestScope } from '../../lib/useRequestScope';
import { useMediaQuery } from '../../lib/useMediaQuery';
import { adaptEvidence, safeHttpUrl } from '../../lib/presentation';

// The gradient background pulls in three + @react-three/fiber (~150kB gzipped) for
// something purely decorative. Lazy so it never sits on the critical path — the app is
// fully usable the moment it renders, and the background fades in behind it.
const ShaderCanvas = React.lazy(() => import('../ShaderCanvas'));
const Backdrop = React.memo((props) => (
  <React.Suspense fallback={null}><ShaderCanvas {...props} /></React.Suspense>
));

export default function InteractiveConsole({ onBackToCaseStudy }) {
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const narrowViewport = useMediaQuery('(max-width: 767px)');
  const navToggle = useRef(null);
  const navigation = useRef(null);
  const restoreNavFocus = useRef(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [authChecking, setAuthChecking] = useState(true);
  const [authBusy, setAuthBusy] = useState(false);
  const [username, setUsername] = useState('');
  const [role, setRole] = useState(null);
  const [tenantId, setTenantId] = useState(null);
  const [organization, setOrganization] = useState('');
  const [industry, setIndustry] = useState('');
  const [loginUser, setLoginUser] = useState('');
  const [loginPwd, setLoginPwd] = useState('');
  const [loginTenant, setLoginTenant] = useState('');
  const [loginError, setLoginError] = useState(null);
  const [authNotice, setAuthNotice] = useState(null);
  const [authMode, setAuthMode] = useState('login');
  const [resetToken, setResetToken] = useState('');
  const [recoveryCode, setRecoveryCode] = useState('');
  const [recoveryUser, setRecoveryUser] = useState('');
  const [recoveryTenant, setRecoveryTenant] = useState('');
  const [newRecoveryPwd, setNewRecoveryPwd] = useState('');
  const [confirmRecoveryPwd, setConfirmRecoveryPwd] = useState('');
  const [showRecoveryPwd, setShowRecoveryPwd] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [activeTab, setActiveTab] = useState('workbench');
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth >= 768);
  const [goal, setGoal] = useState('Recommend a positioning direction using the available evidence');
  const [selectedAgent, setSelectedAgent] = useState('branding');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [currentData, setCurrentData] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyTotal, setHistoryTotal] = useState(null);
  const [historyHasMore, setHistoryHasMore] = useState(false);
  const [historyNextOffset, setHistoryNextOffset] = useState(null);
  const [historyLoadingMore, setHistoryLoadingMore] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(null);
  const [historyVersion, setHistoryVersion] = useState(0);
  const canExecute = !role || role !== 'viewer';
  const canReview = !role || role === 'cmo_reviewer' || role === 'admin';
  const isAdmin = role === 'admin';
  const [copied, setCopied] = useState(false);
  const [network, setNetwork] = useState(null);
  const [networkVersion, setNetworkVersion] = useState(0);
  const [networkError, setNetworkError] = useState(null);
  const [digest, setDigest] = useState(null);
  const [digestLoading, setDigestLoading] = useState(false);
  const [digestError, setDigestError] = useState(null);
  const authRequest = useRequestScope();
  const runRequest = useRequestScope();
  const digestRequest = useRequestScope();
  const historyRequest = useRequestScope();
  const networkRequest = useRequestScope();
  const backdropAgents = useMemo(() => activeTab === 'workbench' ? [selectedAgent] : [], [activeTab, selectedAgent]);

  useEffect(() => {
    if (narrowViewport && sidebarOpen) navigation.current?.querySelector('button')?.focus();
    if (!sidebarOpen && restoreNavFocus.current) {
      navToggle.current?.focus();
      restoreNavFocus.current = false;
    }
  }, [narrowViewport, sidebarOpen]);
  const closeNavigation = () => {
    restoreNavFocus.current = true;
    setSidebarOpen(false);
  };
  const selectTab = (tab) => {
    setActiveTab(tab);
    if (narrowViewport) closeNavigation();
  };
  const navigationKeyDown = (event) => {
    if (!narrowViewport || !sidebarOpen) return;
    if (event.key === 'Escape') { closeNavigation(); return; }
    if (event.key !== 'Tab') return;
    const buttons = [...navigation.current.querySelectorAll('button:not(:disabled)')];
    const first = buttons[0];
    const last = buttons.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  };

  useEffect(() => {
    const pending = authRequest.begin();
    apiJson('/api/me', { signal: pending.signal })
      .then((data) => {
        if (!pending.isCurrent()) return;
        setAuthenticated(Boolean(data.authenticated));
        setUsername(data.username || '');
        setRole(data.role || null);
        setTenantId(data.tenant_id || null);
        setOrganization(data.organization || '');
        setIndustry(data.industry || '');
      })
      .catch((err) => { if (pending.isCurrent() && err.name !== 'AbortError') setLoginError(err.message); })
      .finally(() => { if (pending.isCurrent()) setAuthChecking(false); });
    return authRequest.cancel;
  }, [authRequest]);

  useEffect(() => {
    if (!authenticated) return;
    const pending = historyRequest.begin();
    setHistoryLoading(true);
    setHistoryError(null);
    apiJson('/api/history', { signal: pending.signal })
      .then((data) => {
        if (!pending.isCurrent()) return;
        setHistory(Array.isArray(data.history) ? data.history.map(restoreSavedDecision) : []);
        setHistoryTotal(typeof data.total === 'number' ? data.total : null);
        setHistoryHasMore(Boolean(data.has_more));
        setHistoryNextOffset(typeof data.next_offset === 'number' ? data.next_offset : null);
      })
      .catch((err) => { if (pending.isCurrent() && err.name !== 'AbortError') setHistoryError(err.message); })
      .finally(() => { if (pending.isCurrent()) setHistoryLoading(false); });
    return historyRequest.cancel;
  }, [authenticated, historyVersion, historyRequest]);

  const loadMoreHistory = async () => {
    if (historyLoadingMore || !historyHasMore || historyNextOffset === null) return;
    setHistoryLoadingMore(true);
    setHistoryError(null);
    try {
      const data = await apiJson(`/api/history?limit=50&offset=${historyNextOffset}`);
      const incoming = Array.isArray(data.history) ? data.history.map(restoreSavedDecision) : [];
      setHistory((prev) => {
        const seen = new Set(prev.map((item) => item.decision.id));
        return [...prev, ...incoming.filter((item) => !seen.has(item.decision.id))];
      });
      setHistoryTotal(typeof data.total === 'number' ? data.total : null);
      setHistoryHasMore(Boolean(data.has_more));
      setHistoryNextOffset(typeof data.next_offset === 'number' ? data.next_offset : null);
    } catch (err) {
      setHistoryError(err.message);
    } finally {
      setHistoryLoadingMore(false);
    }
  };

  useEffect(() => {
    if (!authenticated || activeTab !== 'digest' || network) return;
    const pending = networkRequest.begin();
    setNetworkError(null);
    apiJson('/api/digest/network', { signal: pending.signal })
      .then((data) => { if (pending.isCurrent()) setNetwork(data); })
      .catch((err) => { if (pending.isCurrent() && err.name !== 'AbortError') setNetworkError(err.message); });
    return networkRequest.cancel;
  }, [authenticated, activeTab, network, networkVersion, networkRequest]);

  const refreshHistory = () => setHistoryVersion((version) => version + 1);
  const updateReview = (row) => {
    const restored = restoreSavedDecision(row);
    setCurrentData((previous) => previous?.decision.id === row.id ? restored : previous);
    setHistory((previous) => previous.map((item) => item.decision.id === row.id ? restored : item));
  };
  const selectAgent = (id) => {
    runRequest.cancel();
    setSelectedAgent(id);
    setLoading(false);
    setCurrentData(null);
    setError(null);
    setCopied(false);
  };
  const openSaved = (run) => {
    runRequest.cancel();
    setError(null);
    setCopied(false);
    setCurrentData(run);
    const recordedAgent = AGENTS.find(({ id }) => run.decision.reasoning_source?.startsWith(`langgraph:${id}:`));
    if (run.workflow_type === 'run' && recordedAgent) setSelectedAgent(recordedAgent.id);
    setGoal(run.goalStatement);
    setActiveTab('workbench');
    if (narrowViewport) closeNavigation();
    if (!run.needs_detail) {
      setLoading(false);
      return;
    }
    const pending = runRequest.begin();
    setLoading(true);
    apiJson(`/api/decisions/${encodeURIComponent(run.decision.id)}`, { signal: pending.signal })
      .then((data) => {
        if (!pending.isCurrent() || !data?.decision) return;
        const full = restoreSavedDecision(data.decision);
        setCurrentData(full);
        setHistory((previous) => previous.map((item) => item.decision.id === full.decision.id ? full : item));
        const agentMatch = AGENTS.find(({ id }) => full.decision.reasoning_source?.startsWith(`langgraph:${id}:`));
        if (full.workflow_type === 'run' && agentMatch) setSelectedAgent(agentMatch.id);
      })
      .catch((err) => {
        if (pending.isCurrent() && err.name !== 'AbortError') setError(err.message);
      })
      .finally(() => {
        if (pending.isCurrent()) setLoading(false);
      });
  };

  const clearSensitiveAuthFields = () => {
    setLoginPwd('');
    setResetToken('');
    setRecoveryCode('');
    setNewRecoveryPwd('');
    setConfirmRecoveryPwd('');
    setShowPassword(false);
    setShowRecoveryPwd(false);
  };

  const resetWorkspaceState = () => {
    runRequest.cancel();
    digestRequest.cancel();
    historyRequest.cancel();
    networkRequest.cancel();
    setLoading(false);
    setDigestLoading(false);
    setAuthenticated(false);
    setCurrentData(null);
    setHistory([]);
    setHistoryTotal(null);
    setHistoryHasMore(false);
    setHistoryNextOffset(null);
    setHistoryError(null);
    setNetwork(null);
    setNetworkError(null);
    setDigest(null);
    setDigestError(null);
    setSelectedAgent('branding');
    setActiveTab('workbench');
    setGoal('');
    clearSensitiveAuthFields();
    setLoginUser('');
    setLoginTenant('');
    setRecoveryUser('');
    setRecoveryTenant('');
    setUsername('');
    setRole(null);
    setTenantId(null);
    setOrganization('');
    setIndustry('');
    setCopied(false);
  };

  const switchAuthMode = (nextMode) => {
    setAuthMode(nextMode);
    setLoginError(null);
    setAuthNotice(null);
    clearSensitiveAuthFields();
  };

  const handleSessionExpired = (message = 'Your session expired. Sign in again.') => {
    resetWorkspaceState();
    setError(null);
    setLoginError(null);
    setAuthMode('login');
    setAuthNotice(message);
  };

  const handleLogin = async (e) => {
    e.preventDefault();
    if (authBusy) return;
    const pending = authRequest.begin();
    setLoginError(null);
    setAuthNotice(null);
    setAuthBusy(true);
    try {
      const body = { username: loginUser, password: loginPwd };
      if (loginTenant.trim()) body.tenant = loginTenant.trim();
      const data = await apiJson('/api/login', { method: 'POST', signal: pending.signal,
        body: JSON.stringify(body) });
      if (!pending.isCurrent()) return;
      setAuthenticated(true);
      setUsername(data.username || loginUser);
      setRole(data.role || null);
      setTenantId(data.tenant_id || null);
      setOrganization(data.organization || '');
      setIndustry(data.industry || '');
      clearSensitiveAuthFields();
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') {
        const waitNote = err.status === 429 && err.retryAfter
          ? ` Please wait ${err.retryAfter} seconds before trying again.`
          : '';
        setLoginError(`${err.message}${waitNote}`);
      }
    } finally {
      if (pending.isCurrent()) setAuthBusy(false);
    }
  };

  const handleResetConfirm = async (e) => {
    e.preventDefault();
    if (authBusy) return;
    setLoginError(null);
    setAuthNotice(null);
    if (newRecoveryPwd !== confirmRecoveryPwd) {
      setLoginError('New passwords do not match.');
      return;
    }
    const pending = authRequest.begin();
    setAuthBusy(true);
    try {
      await apiJson('/api/v1/auth/password-reset/confirm', {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify({
          token: resetToken.trim(),
          new_password: newRecoveryPwd,
        }),
      });
      if (!pending.isCurrent()) return;
      clearSensitiveAuthFields();
      setAuthMode('login');
      setAuthNotice('Password reset complete. Sign in with your new password.');
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') {
        const waitNote = err.status === 429 && err.retryAfter
          ? ` Please wait ${err.retryAfter} seconds before trying again.`
          : '';
        setLoginError(`${err.message}${waitNote}`);
      }
    } finally {
      if (pending.isCurrent()) setAuthBusy(false);
    }
  };

  const handleAccountRecover = async (e) => {
    e.preventDefault();
    if (authBusy) return;
    setLoginError(null);
    setAuthNotice(null);
    if (newRecoveryPwd !== confirmRecoveryPwd) {
      setLoginError('New passwords do not match.');
      return;
    }
    const cleanUser = recoveryUser.trim();
    const cleanTenant = recoveryTenant.trim();
    const payload = {
      username: cleanUser,
      recovery_code: recoveryCode.trim(),
      new_password: newRecoveryPwd,
    };
    if (cleanTenant) payload.tenant = cleanTenant;
    const pending = authRequest.begin();
    setAuthBusy(true);
    try {
      const data = await apiJson('/api/v1/auth/recover', {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify(payload),
      });
      if (!pending.isCurrent()) return;
      const rem = typeof data?.remaining_recovery_codes === 'number' ? data.remaining_recovery_codes : 0;
      const regenNote = rem === 0 ? ' Generate fresh recovery codes after signing in.' : '';
      clearSensitiveAuthFields();
      setLoginUser(cleanUser);
      setLoginTenant(cleanTenant);
      setAuthMode('login');
      setAuthNotice(
        `Account recovered. ${rem} recovery code${rem === 1 ? '' : 's'} remaining.${regenNote} Sign in with your new password.`
      );
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') {
        const waitNote = err.status === 429 && err.retryAfter
          ? ` Please wait ${err.retryAfter} seconds before trying again.`
          : '';
        setLoginError(`${err.message}${waitNote}`);
      }
    } finally {
      if (pending.isCurrent()) setAuthBusy(false);
    }
  };

  const handleLogout = async () => {
    if (authBusy) return;
    runRequest.cancel();
    digestRequest.cancel();
    historyRequest.cancel();
    networkRequest.cancel();
    setLoading(false);
    setDigestLoading(false);
    setAuthBusy(true);
    setError(null);
    const pending = authRequest.begin();
    try {
      await apiJson('/api/logout', { method: 'POST', signal: pending.signal });
      if (!pending.isCurrent()) return;
      resetWorkspaceState();
      setAuthMode('login');
      setAuthNotice(null);
      setLoginError(null);
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') setError(`Sign out failed: ${err.message}`);
    } finally {
      if (pending.isCurrent()) setAuthBusy(false);
    }
  };

  const handleSubmit = async (e) => {
    e?.preventDefault();
    if (loading || !canExecute) return;
    if (!goal.trim()) { setError('Enter a business goal.'); return; }
    const submittedGoal = goal.trim();
    const pending = runRequest.begin();
    setLoading(true);
    setError(null);
    setCopied(false);
    try {
      const json = await apiJson('/api/run', { method: 'POST', signal: pending.signal,
        body: JSON.stringify({ goal: submittedGoal, agent_type: selectedAgent }) });
      if (!pending.isCurrent()) return;
      const runRecord = newRunRecord(json, submittedGoal);
      setCurrentData(runRecord);
      setHistory((previous) => [runRecord, ...previous]);
      refreshHistory();
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') setError(err.message);
    } finally {
      if (pending.isCurrent()) setLoading(false);
    }
  };

  const runDigest = async () => {
    if (digestLoading || !canExecute) return;
    const pending = digestRequest.begin();
    setDigestLoading(true);
    setDigestError(null);
    try {
      const data = await apiJson('/api/digest', { method: 'POST', signal: pending.signal, body: '{}' });
      if (!pending.isCurrent()) return;
      setDigest(data);
      if (data.network) setNetwork(data.network);
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') setDigestError(err.message);
    } finally {
      if (pending.isCurrent()) setDigestLoading(false);
    }
  };

  const handleKeyDown = (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') handleSubmit(e);
  };
  const handleCopy = async () => {
    if (!currentData?.positioning) return;
    const md = `# Positioning Strategy Brief\n\n**Strategy:** ${currentData.decision.selected_option}\n**State:** ${currentData.positioning.state || 'Unavailable'}\n**Confidence:** ${currentData.decision.confidence}\n\n## Business Goal\n${currentData.goalStatement}\n\n## Positioning Statement\n${currentData.positioning.statement}\n\n## Strategic Rationale\n${currentData.decision.rationale}\n\n## Identified Risks\n${currentData.decision.risks}\n`;
    try {
      await navigator.clipboard.writeText(md);
      setCopied(true);
    } catch { setError('Could not copy the report. Use the Markdown download instead.'); }
  };
  const handleExportMd = async () => {
    if (!currentData?.positioning) return;
    setError(null);
    try {
      const res = await fetch('/api/export/markdown', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
        body: JSON.stringify({ decision_id: currentData.decision?.id }) });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.message || data.error || `Export failed (${res.status})`);
      }
      const url = window.URL.createObjectURL(await res.blob());
      const a = document.createElement('a');
      a.href = url;
      a.download = `positioning-brief-${currentData.decision.id}.md`;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => window.URL.revokeObjectURL(url), 0);
    } catch (err) { setError(err.message); }
  };

  if (authChecking) {
    return (
      <div className="bg-[#FBF9F5] min-h-screen flex items-center justify-center text-xs text-[#44403C]">
        Loading Assay...
      </div>
    );
  }

  // Render Login Modal if unauthenticated (Clean Swiss Intelligence Terminal)
  if (!authenticated) {
    return (
      <div className="bg-[#F6F5F1] text-[#111315] font-sans antialiased min-h-screen flex items-center justify-center p-4 relative select-none">
        <div className="w-full max-w-[400px] space-y-4 relative z-10">

          <div className="flex items-center justify-between border-b border-[#D4D1C7] pb-3">
            <div className="space-y-0.5 text-left">
              <span className="font-mono text-[10.5px] uppercase tracking-wider text-[#4A505C]">
                Governed Intelligence Workbench
              </span>
              <h1 className="text-xl font-display font-bold tracking-tight text-[#111315]">
                Assay
              </h1>
            </div>
            {onBackToCaseStudy && (
              <button
                onClick={onBackToCaseStudy}
                className="text-xs text-[#2563EB] hover:text-[#111315] font-mono transition-colors cursor-pointer"
              >
                ← Showcase
              </button>
            )}
          </div>

          <div className="bg-[#FFFFFF] border border-[#111315] shadow-sm">
            {/* Terminal Header Strip */}
            <div className="flex items-center justify-between border-b border-[#111315] bg-[#ECEAE3]/70 px-4 py-2 text-xs font-mono">
              <span className="font-semibold text-[#111315]">AUTH GATEWAY</span>
              <span className="text-[10.5px] text-[#4A505C]">OPERATIONAL CONSOLE</span>
            </div>

            <div className="p-6 space-y-5">
              <div role="tablist" aria-label="Authentication mode" className="grid grid-cols-3 border border-[#D4D1C7] bg-[#F6F5F1] text-[11px] font-mono">
                <button
                  type="button"
                  role="tab"
                  aria-selected={authMode === 'login'}
                  onClick={() => switchAuthMode('login')}
                  className={`py-2 px-2 font-medium transition-colors cursor-pointer ${
                    authMode === 'login' ? 'bg-[#111315] text-[#FFFFFF]' : 'text-[#4A505C] hover:text-[#111315]'
                  }`}
                >
                  Sign in
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={authMode === 'reset'}
                  onClick={() => switchAuthMode('reset')}
                  className={`py-2 px-2 font-medium border-x border-[#D4D1C7] transition-colors cursor-pointer ${
                    authMode === 'reset' ? 'bg-[#111315] text-[#FFFFFF]' : 'text-[#4A505C] hover:text-[#111315]'
                  }`}
                >
                  Reset token
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={authMode === 'recover'}
                  onClick={() => switchAuthMode('recover')}
                  className={`py-2 px-2 font-medium transition-colors cursor-pointer ${
                    authMode === 'recover' ? 'bg-[#111315] text-[#FFFFFF]' : 'text-[#4A505C] hover:text-[#111315]'
                  }`}
                >
                  Recovery code
                </button>
              </div>

              {authNotice && (
                <div role="status" className="p-3 bg-[#ECFDF5] border border-[#047857]/30 text-[#065F46] text-xs font-mono flex items-start gap-2">
                  <Check className="w-4 h-4 text-[#047857] shrink-0 mt-0.5" />
                  <span>{authNotice}</span>
                </div>
              )}

              {loginError && (
                <div role="alert" className="p-3 bg-[#FEF2F2] border border-[#B91C1C]/30 text-[#991B1B] text-xs font-mono flex items-start gap-2">
                  <AlertCircle className="w-4 h-4 text-[#B91C1C] shrink-0 mt-0.5" />
                  <span>{loginError}</span>
                </div>
              )}

              {authMode === 'login' && (
                <form onSubmit={handleLogin} className="space-y-4">
                  <div className="space-y-1.5">
                    <label htmlFor="operator-username" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Operator Username
                    </label>
                    <div className="relative">
                      <User className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-[#4A505C]" />
                      <input
                        id="operator-username" autoComplete="username"
                        type="text"
                        value={loginUser}
                        onChange={(e) => setLoginUser(e.target.value)}
                        required
                        autoFocus
                        className="w-full pl-9 pr-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                        placeholder="admin"
                      />
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="operator-password" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Access Password
                    </label>
                    <div className="relative">
                      <Lock className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-[#4A505C]" />
                      <input
                        id="operator-password" autoComplete="current-password"
                        type={showPassword ? 'text' : 'password'}
                        value={loginPwd}
                        onChange={(e) => setLoginPwd(e.target.value)}
                        required
                        className="w-full pl-9 pr-10 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                        placeholder="••••••••"
                      />
                      <button
                        type="button"
                        aria-label={showPassword ? "Hide password" : "Show password"}
                        onClick={() => setShowPassword(!showPassword)}
                        className="absolute right-3 top-1/2 -translate-y-1/2 text-[#4A505C] hover:text-[#111315] transition-colors p-0.5 cursor-pointer"
                      >
                        {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                      </button>
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="operator-tenant" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Workspace / Tenant (optional)
                    </label>
                    <div className="relative">
                      <Building2 className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-[#4A505C]" />
                      <input
                        id="operator-tenant"
                        type="text"
                        value={loginTenant}
                        onChange={(e) => setLoginTenant(e.target.value)}
                        className="w-full pl-9 pr-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                        placeholder="default"
                      />
                    </div>
                  </div>

                  <button
                    type="submit" disabled={authBusy}
                    className="w-full mt-2 py-2.5 px-4 bg-[#111315] hover:bg-[#2563EB] text-[#FFFFFF] font-mono font-medium text-xs transition-colors shadow-xs flex items-center justify-center gap-2 cursor-pointer active:scale-[0.98]"
                  >
                    <Lock size={12} strokeWidth={2} />
                    <span>{authBusy ? "Authenticating…" : "Authenticate Operator"}</span>
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </form>
              )}

              {authMode === 'reset' && (
                <form onSubmit={handleResetConfirm} className="space-y-4">
                  <div className="space-y-1.5">
                    <label htmlFor="reset-token-input" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Reset Token
                    </label>
                    <input
                      id="reset-token-input"
                      type="text"
                      value={resetToken}
                      onChange={(e) => setResetToken(e.target.value)}
                      required
                      autoFocus
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="assay_rst_..."
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="reset-new-password" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      New Password
                    </label>
                    <div className="relative">
                      <input
                        id="reset-new-password"
                        autoComplete="new-password"
                        type={showRecoveryPwd ? 'text' : 'password'}
                        value={newRecoveryPwd}
                        onChange={(e) => setNewRecoveryPwd(e.target.value)}
                        required
                        className="w-full pl-3.5 pr-10 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                        placeholder="Minimum 12 characters"
                      />
                      <button
                        type="button"
                        aria-label={showRecoveryPwd ? "Hide new password" : "Show new password"}
                        onClick={() => setShowRecoveryPwd(!showRecoveryPwd)}
                        className="absolute right-3 top-1/2 -translate-y-1/2 text-[#4A505C] hover:text-[#111315] p-0.5 cursor-pointer"
                      >
                        {showRecoveryPwd ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                      </button>
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="reset-confirm-password" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Confirm New Password
                    </label>
                    <input
                      id="reset-confirm-password"
                      autoComplete="new-password"
                      type={showRecoveryPwd ? 'text' : 'password'}
                      value={confirmRecoveryPwd}
                      onChange={(e) => setConfirmRecoveryPwd(e.target.value)}
                      required
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="Re-enter new password"
                    />
                  </div>

                  <button
                    type="submit"
                    disabled={authBusy}
                    className="w-full mt-2 py-2.5 px-4 bg-[#111315] hover:bg-[#2563EB] text-[#FFFFFF] font-mono font-medium text-xs transition-colors shadow-xs flex items-center justify-center gap-2 cursor-pointer active:scale-[0.98]"
                  >
                    <KeyRound size={12} strokeWidth={2} />
                    <span>{authBusy ? "Resetting…" : "Reset Password"}</span>
                  </button>
                </form>
              )}

              {authMode === 'recover' && (
                <form onSubmit={handleAccountRecover} className="space-y-4">
                  <div className="space-y-1.5">
                    <label htmlFor="recover-username" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Username
                    </label>
                    <input
                      id="recover-username"
                      autoComplete="username"
                      type="text"
                      value={recoveryUser}
                      onChange={(e) => setRecoveryUser(e.target.value)}
                      required
                      autoFocus
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="operator"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="recover-code" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Recovery Code
                    </label>
                    <input
                      id="recover-code"
                      type="text"
                      value={recoveryCode}
                      onChange={(e) => setRecoveryCode(e.target.value)}
                      required
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="assay_rc_XXXX-XXXX-XXXX-XXXX"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="recover-tenant" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Workspace / Tenant (optional)
                    </label>
                    <input
                      id="recover-tenant"
                      type="text"
                      value={recoveryTenant}
                      onChange={(e) => setRecoveryTenant(e.target.value)}
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="default"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="recover-new-password" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      New Password
                    </label>
                    <div className="relative">
                      <input
                        id="recover-new-password"
                        autoComplete="new-password"
                        type={showRecoveryPwd ? 'text' : 'password'}
                        value={newRecoveryPwd}
                        onChange={(e) => setNewRecoveryPwd(e.target.value)}
                        required
                        className="w-full pl-3.5 pr-10 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                        placeholder="Minimum 12 characters"
                      />
                      <button
                        type="button"
                        aria-label={showRecoveryPwd ? "Hide new password" : "Show new password"}
                        onClick={() => setShowRecoveryPwd(!showRecoveryPwd)}
                        className="absolute right-3 top-1/2 -translate-y-1/2 text-[#4A505C] hover:text-[#111315] p-0.5 cursor-pointer"
                      >
                        {showRecoveryPwd ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                      </button>
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="recover-confirm-password" className="block text-xs font-mono uppercase tracking-wider text-[#4A505C]">
                      Confirm New Password
                    </label>
                    <input
                      id="recover-confirm-password"
                      autoComplete="new-password"
                      type={showRecoveryPwd ? 'text' : 'password'}
                      value={confirmRecoveryPwd}
                      onChange={(e) => setConfirmRecoveryPwd(e.target.value)}
                      required
                      className="w-full px-3.5 py-2.5 bg-[#FFFFFF] border border-[#D4D1C7] text-xs text-[#111315] font-mono placeholder-[#A0A6B2] focus:outline-none focus:border-[#111315] transition-colors"
                      placeholder="Re-enter new password"
                    />
                  </div>

                  <button
                    type="submit"
                    disabled={authBusy}
                    className="w-full mt-2 py-2.5 px-4 bg-[#111315] hover:bg-[#2563EB] text-[#FFFFFF] font-mono font-medium text-xs transition-colors shadow-xs flex items-center justify-center gap-2 cursor-pointer active:scale-[0.98]"
                  >
                    <KeyRound size={12} strokeWidth={2} />
                    <span>{authBusy ? "Recovering…" : "Recover Account"}</span>
                  </button>
                </form>
              )}

              <p className="text-xs text-[#4A505C]">
                {authMode === 'login'
                  ? 'Use the operator credentials configured for this server.'
                  : 'Minimum 12 characters. Spaces are preserved exactly as entered.'}
              </p>
            </div>
          </div>

        </div>
      </div>
    );
  }

  // Render Full Workspace Application with Left Sidebar
  return (
    <div className="bg-[#FBF9F5] text-[#1C1917] font-sans antialiased min-h-screen flex selection:bg-[#1C1917]/20 selection:text-[#1C1917] relative overflow-hidden">

      {/* Ambient gradient background, tinted by whichever agent is in focus */}
      {!reducedMotion && <Backdrop agents={backdropAgents} />}

      {/* Left Navigation Sidebar */}
      {narrowViewport && sidebarOpen && <button aria-label="Close navigation overlay" onClick={closeNavigation}
        className="fixed inset-0 z-30 bg-black/30" />}
      <aside id="console-navigation" ref={navigation} onKeyDown={navigationKeyDown}
        role={narrowViewport && sidebarOpen ? 'dialog' : undefined}
        aria-modal={narrowViewport && sidebarOpen ? true : undefined}
        aria-label="Console navigation"
        className={`fixed inset-y-0 left-0 z-40 bg-[#FAF8F5]/95 backdrop-blur-xl border-r border-[#E7E2D8] transition-all duration-300 flex flex-col justify-between ${
          sidebarOpen ? 'w-64' : 'w-16'
        } ${narrowViewport && !sidebarOpen ? 'hidden' : ''} overflow-y-auto`}
      >
        <div className="space-y-6 p-4">
          {/* Brand Header */}
          <div className="flex items-center justify-between">
            {sidebarOpen ? (
              <div className="flex items-center gap-2.5">
                <span className="font-bold text-base tracking-tight text-[#1C1917]">Assay</span>
                <span className="text-[10px] font-mono text-[#44403C] border border-[#E0DACE] px-1.5 py-0.5 rounded bg-[#F2EEE7]">v1.0</span>
              </div>
            ) : (
              <span className="font-bold text-lg text-[#44403C] mx-auto">A</span>
            )}
            <button
              aria-label={narrowViewport ? 'Close navigation' : 'Toggle sidebar'}
              onClick={() => narrowViewport ? closeNavigation() : setSidebarOpen(!sidebarOpen)}
              className="p-1 rounded-lg text-[#44403C] hover:text-[#1C1917] hover:bg-[#F2EEE7] transition-colors"
              title="Toggle Sidebar"
            >
              {sidebarOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
            </button>
          </div>

          {/* Navigation Menu Links */}
          <nav className="space-y-1">
            <button
              aria-label="Workbench" onClick={() => selectTab('workbench')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'workbench'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <Sparkles className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>Workbench</span>}
            </button>

            <button
              aria-label="Content Studio" onClick={() => selectTab('studio')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'studio'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <PenTool className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>Content Studio</span>}
            </button>

            <button
              aria-label="Agent Chat" onClick={() => selectTab('chat')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'chat'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <MessageSquare className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>Agent Chat</span>}
            </button>

            <button
              aria-label="Decision History" onClick={() => selectTab('history')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'history'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <History className="w-4 h-4 shrink-0" />
              {sidebarOpen && (
                <div className="flex items-center justify-between flex-1">
                  <span>Decision History</span>
                  {history.length > 0 && (
                    <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono bg-white/20 text-current">{history.length}</span>
                  )}
                </div>
              )}
            </button>

            <button
              aria-label="On-demand Digest" onClick={() => selectTab('digest')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'digest'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <Network className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>On-demand Digest</span>}
            </button>

            <button
              aria-label="Knowledge Base" onClick={() => selectTab('knowledge')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'knowledge'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <Database className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>Knowledge Base</span>}
            </button>

            <button
              aria-label="API & Integrations" onClick={() => selectTab('integrations')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'integrations'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <Plug className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>API &amp; Integrations</span>}
            </button>

            <button
              aria-label="Account Security" onClick={() => selectTab('account')}
              className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                activeTab === 'account'
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <KeyRound className="w-4 h-4 shrink-0" />
              {sidebarOpen && <span>Account</span>}
            </button>

            {isAdmin && (
              <button
                aria-label="User Management" onClick={() => selectTab('users')}
                className={`w-full flex items-center gap-3 px-3 py-2 rounded-xl text-xs font-medium transition-all ${
                  activeTab === 'users'
                    ? 'bg-[#1C1917] text-white shadow-xs'
                    : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
                }`}
              >
                <Users className="w-4 h-4 shrink-0" />
                {sidebarOpen && <span>Users</span>}
              </button>
            )}
          </nav>

          {/* Recent Runs Sublist */}
          {sidebarOpen && history.length > 0 && (
            <div className="pt-4 border-t border-[#E7E2D8] space-y-2">
              <span className="text-[10px] font-mono uppercase tracking-wider text-[#44403C]">Recent Runs</span>
              <div className="space-y-1 max-h-48 overflow-y-auto">
                {history.map((run, idx) => (
                  <button
                    key={idx}
                    aria-label={`Open ${run.decision.selected_option}, decision ${run.decision.id}`}
                    onClick={() => openSaved(run)}
                    className="w-full text-left p-2 rounded-lg bg-white/60 hover:bg-white border border-[#E0DACE] text-[11px] text-[#44403C] hover:text-[#1C1917] transition-all truncate"
                  >
                    <div className="font-medium truncate">{run.decision.selected_option}</div>
                    <div className="text-[10px] font-mono text-[#44403C]">{run.timestamp}</div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* User Profile Footer */}
        <div className="p-4 border-t border-[#E7E2D8] flex items-center justify-between">
          {sidebarOpen ? (
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="w-7 h-7 rounded-lg bg-[#F2EEE7] border border-[#E0DACE] flex items-center justify-center text-xs font-semibold text-[#1C1917] shrink-0">
                {(username || 'A').slice(0, 1).toUpperCase()}
              </div>
              <div className="text-xs min-w-0">
                <div className="font-medium text-[#1C1917] truncate">{username}</div>
                <div className="text-[10px] text-[#44403C] truncate">
                  {role ? `${role}` : 'Operator'}
                  {(organization || tenantId) ? ` · ${organization || tenantId}` : ''}
                </div>
              </div>
            </div>
          ) : null}
          <button
            onClick={handleLogout} disabled={authBusy}
            className="p-1.5 rounded-lg text-[#44403C] hover:text-[#1C1917] hover:bg-[#F2EEE7] transition-colors"
            title="Sign out"
          >
            <LogOut className="w-4 h-4" />
          </button>
        </div>
      </aside>

      {/* Main Workspace Area (Offset by Sidebar Width) */}
      <main inert={narrowViewport && sidebarOpen ? true : undefined} className={`flex-1 min-w-0 w-full break-words transition-all duration-300 min-h-screen flex flex-col relative z-10 ${
        sidebarOpen ? 'md:pl-64' : 'md:pl-16'
      }`}>

        {/* Workspace Top Header */}
        <header className="sticky top-0 z-30 border-b border-[#E7E2D8] bg-[#FBF9F5]/90 backdrop-blur-md px-4 md:px-8 py-4 flex flex-wrap items-center justify-between gap-3">
          <button ref={navToggle} aria-label="Open navigation" aria-controls="console-navigation" aria-expanded={sidebarOpen}
            onClick={() => setSidebarOpen(true)} className="md:hidden p-3 border rounded"><Menu className="w-4 h-4" /></button>
          <div>
            <h2 className="text-sm font-semibold text-[#1C1917] capitalize">
              {activeTab === 'workbench' && 'Positioning Workbench'}
              {activeTab === 'studio' && 'Social & Content Studio'}
              {activeTab === 'chat' && 'Agent Chat & /triage Bridge'}
              {activeTab === 'history' && 'Decision History'}
              {activeTab === 'digest' && 'On-demand Executive Digest'}
              {activeTab === 'knowledge' && 'Generated Knowledge Summary'}
              {activeTab === 'integrations' && 'API & Integrations'}
              {activeTab === 'account' && 'Account Security'}
              {activeTab === 'users' && 'User Management'}
              {activeTab === 'settings' && 'Runtime Settings'}
            </h2>
            <p className="text-[11px] text-[#44403C]">
              {activeTab === 'workbench' && 'Choose a specialist, submit a goal, and review the result and its risk flags'}
              {activeTab === 'studio' && 'Generate blogs, promotional emails, and social posts with personas, two-layer verification, and HITL review'}
              {activeTab === 'chat' && 'Talk to one agent and its memory, or bridge two without their memories mixing'}
              {activeTab === 'history' && 'Audit trail of past strategy executions and CMO ratifications'}
              {activeTab === 'digest' && 'Cross-agent competitor intelligence, grounded in cited sources'}
              {activeTab === 'knowledge' && 'Generated summaries from the selected result; inspect chat for retrieved facts and admitted memory'}
              {activeTab === 'integrations' && 'Readiness probes, OpenAPI 3.1, MCP & A2A endpoints, and scoped M2M API keys'}
              {activeTab === 'account' && 'Change your password and manage one-time offline recovery codes'}
              {activeTab === 'users' && 'Create tenant users, assign roles, issue reset tokens, unlock accounts, and revoke sessions'}
              {activeTab === 'settings' && 'Model provider configuration and inference limits'}
              {industry ? ` · ${industry}` : ''}
            </p>
          </div>

          <div className="flex items-center gap-3">
            {onBackToCaseStudy && (
              <button
                onClick={onBackToCaseStudy}
                className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-medium border border-[#D4D1C7] bg-white hover:bg-[#F2EEE7] text-[#1C1917] transition-colors"
              >
                ← Return to Showcase
              </button>
            )}
            <p className="text-xs text-[#44403C]">Model configured by server</p>
          </div>
        </header>

        {error && <p role="alert" className="px-6 py-3 text-xs text-red-700">{error}</p>}
        {historyError && <div role="alert" className="px-6 py-3 text-xs text-red-700">
          History unavailable: {historyError} <button onClick={refreshHistory}>Retry history</button>
        </div>}
        {historyLoading && <p role="status" className="px-6 py-2 text-xs">Loading saved decisions…</p>}

        {/* Tab 1: Workbench View */}
        {activeTab === 'workbench' && (
          <div className="flex-1 max-w-4xl w-full mx-auto px-6 py-8 space-y-6">

            {/* Unified Prompt Input Box */}
            <div className="space-y-3">
              <form
                onSubmit={handleSubmit}
                className="bg-white/90 backdrop-blur-xl border border-[#E7E2D8] focus-within:border-[#D97757] focus-within:ring-2 focus-within:ring-[#D97757]/20 rounded-2xl transition-all shadow-[0_4px_20px_rgba(0,0,0,0.03)] overflow-hidden"
              >
                <div className="p-4">
                  <label htmlFor="business-goal" className="sr-only">Business Goal</label>
                  <textarea id="business-goal"
                    value={goal}
                    onChange={(e) => setGoal(e.target.value)}
                    onKeyDown={handleKeyDown}
                    rows={3}
                    required
                    className="w-full bg-transparent border-0 text-xs text-[#1C1917] placeholder-[#A8A29E] focus:outline-none focus:ring-0 resize-none leading-relaxed"
                    placeholder="Describe your business goal to trigger positioning development..."
                  />
                </div>

                <div className="px-4 py-3 bg-[#F7F5F0]/90 border-t border-[#E7E2D8] flex flex-wrap items-center justify-end gap-3">
                  <div className="flex items-center gap-3">
                    <span className="hidden sm:inline-block text-[10px] font-mono text-[#44403C]">
                      Press <kbd className="px-1.5 py-0.5 border border-[#E0DACE] rounded bg-white font-sans text-[10px]">⌘</kbd> + <kbd className="px-1.5 py-0.5 border border-[#E0DACE] rounded bg-white font-sans text-[10px]">Enter</kbd>
                    </span>
                    <button
                      type="submit"
                      disabled={loading || !canExecute}
                      className="px-4 py-2 bg-[#1C1917] hover:bg-[#44403C] text-white font-medium text-xs rounded-xl transition-all shadow-sm flex items-center gap-1.5 disabled:opacity-60"
                    >
                      {loading ? (
                        <div className="w-3.5 h-3.5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                      ) : (
                        <Sparkles className="w-3.5 h-3.5" />
                      )}
                      <span>{loading ? 'Running...' : 'Run Agent'}</span>
                    </button>
                  </div>
                </div>
              </form>

              {!canExecute && (
                <p role="status" className="text-xs text-[#44403C]">
                  Read-only viewer role — running agents is disabled for this account.
                </p>
              )}

              <div role="group" aria-label="Select specialist" className="flex flex-wrap items-center gap-2 pb-1 text-xs">
                {AGENTS.map(({ id, label, Icon }) => (
                  <button key={id} type="button" onClick={() => selectAgent(id)} aria-pressed={selectedAgent === id}
                    className={`px-3 py-2 rounded-xl border text-xs font-semibold flex items-center gap-1.5 ${selectedAgent === id ? 'bg-[#1C1917] text-white border-[#D97757]' : 'bg-white text-[#44403C] border-[#E0DACE]'}`}>
                    <Icon className="w-3.5 h-3.5" />{label} Agent
                  </button>
                ))}
              </div>
            </div>

            {loading && <p role="status" className="p-4 text-xs text-[#44403C]">Waiting for the selected agent to return. Progress details are unavailable.</p>}

            {/* Example task prompts */}
            {!currentData && !loading && (
              <div className="space-y-4 pt-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-mono uppercase tracking-wider text-[#44403C]">Try a brief</span>
                  <span className="text-[10px] text-[#44403C]">Choose a starting point, then edit the brief</span>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <button
                    onClick={() => setGoal("Recommend a positioning direction using the available audience and competitor evidence")}
                    className="p-4 text-left rounded-2xl bg-white/80 hover:bg-white border border-[#E7E2D8] hover:border-[#D97757]/50 transition-all space-y-2 group shadow-xs hover:shadow-md"
                  >
                    <div className="flex items-center gap-2">
                      <Sparkles className="w-4 h-4 text-[#44403C]" />
                      <h4 className="text-xs font-bold text-[#1C1917] group-hover:text-[#44403C] transition-colors">Positioning direction</h4>
                    </div>
                    <p className="text-xs text-[#44403C] leading-relaxed">Find a position grounded in the supplied audience and competitor context.</p>
                  </button>

                  <button
                    onClick={() => setGoal("Review the proposed product claims and identify assumptions that need human review")}
                    className="p-4 text-left rounded-2xl bg-white/80 hover:bg-white border border-[#E7E2D8] hover:border-[#D97757]/50 transition-all space-y-2 group shadow-xs hover:shadow-md"
                  >
                    <div className="flex items-center gap-2">
                      <ShieldCheck className="w-4 h-4 text-[#44403C]" />
                      <h4 className="text-xs font-bold text-[#1C1917] group-hover:text-[#44403C] transition-colors">Claim review</h4>
                    </div>
                    <p className="text-xs text-[#44403C] leading-relaxed">Identify claims that need evidence before a team publishes them.</p>
                  </button>

                  <button
                    onClick={() => setGoal("Recommend product messaging using confirmed features and clearly state missing evidence")}
                    className="p-4 text-left rounded-2xl bg-white/80 hover:bg-white border border-[#E7E2D8] hover:border-[#D97757]/50 transition-all space-y-2 group shadow-xs hover:shadow-md"
                  >
                    <div className="flex items-center gap-2">
                      <Database className="w-4 h-4 text-[#44403C]" />
                      <h4 className="text-xs font-bold text-[#1C1917] group-hover:text-[#44403C] transition-colors">Product messaging</h4>
                    </div>
                    <p className="text-xs text-[#44403C] leading-relaxed">Connect confirmed product features to a customer problem without inventing performance.</p>
                  </button>

                  <button
                    onClick={() => setGoal("Suggest a useful customer information event using the supplied goals and constraints")}
                    className="p-4 text-left rounded-2xl bg-white/80 hover:bg-white border border-[#E7E2D8] hover:border-[#D97757]/50 transition-all space-y-2 group shadow-xs hover:shadow-md"
                  >
                    <div className="flex items-center gap-2">
                      <Lock className="w-4 h-4 text-[#44403C]" />
                      <h4 className="text-xs font-bold text-[#1C1917] group-hover:text-[#44403C] transition-colors">Event planning</h4>
                    </div>
                    <p className="text-xs text-[#44403C] leading-relaxed">Choose an audience and format, with assumptions kept visible.</p>
                  </button>
                </div>
              </div>
            )}

            {currentData && !loading && (currentData.workflow_type !== 'run' || !currentData.result_available || !currentData.positioning) && (
              <div className="space-y-3">
                {currentData.workflow_type === 'social_content' && currentData.result_available && currentData.deliverable
                  ? <ContentDeliverableView data={currentData} />
                  : <SavedConversation data={currentData} />}
                {currentData.workflow_type !== 'social_content' && <ExecutionDetails metrics={currentData.metrics} />}
                <DecisionReview decisionId={currentData.decision.id} userRole={role} onUpdated={updateReview} />
              </div>
            )}

            {/* Document Artifact Brief Card */}
            {currentData?.result_available && currentData.workflow_type === 'run' && currentData.positioning && !loading && (
              <div className="bg-white/90 backdrop-blur-xl border border-[#E7E2D8] rounded-2xl p-6 space-y-6 shadow-[0_8px_30px_rgba(0,0,0,0.04)] print-artifact relative">

                {currentData.notice && (
                  <div role="status" className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                    <span>{currentData.notice}</span>
                  </div>
                )}

                {currentData.grounding && (
                  <div className="p-3 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] flex flex-wrap items-center gap-2 text-[11px] text-[#1C1917]">
                    <span className="font-semibold uppercase tracking-wider text-[10px]">Grounding Verification:</span>
                    <span className={`px-2 py-0.5 rounded font-mono text-[10px] border ${
                      currentData.grounding.verified === false || currentData.grounding.passed === false
                        ? 'bg-amber-50 text-amber-900 border-amber-300'
                        : 'bg-emerald-50 text-emerald-800 border-emerald-200'
                    }`}>
                      {typeof currentData.grounding.verified === 'boolean'
                        ? (currentData.grounding.verified ? 'verified' : 'flagged')
                        : (currentData.grounding.status || 'checked')}
                    </span>
                    {typeof currentData.grounding.unsupported_count === 'number' && (
                      <span className="font-mono text-[10px] text-[#44403C]">
                        unsupported: {currentData.grounding.unsupported_count}
                      </span>
                    )}
                    {typeof currentData.grounding.supported_count === 'number' && (
                      <span className="font-mono text-[10px] text-[#44403C]">
                        supported: {currentData.grounding.supported_count}
                      </span>
                    )}
                  </div>
                )}

                <ExecutionDetails metrics={currentData.metrics} />
                <DecisionReview decisionId={currentData.decision.id} userRole={role} onUpdated={updateReview} />
                <button onClick={() => {
                  setGoal(`Revise positioning for: ${currentData.goalStatement}`);
                  setCurrentData(null);
                }} className="px-3 py-2 border rounded text-xs">Request AI revision</button>

                {/* Header with Copy, Download, AND Dismiss (X) */}
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-4 border-b border-[#E7E2D8]">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-mono uppercase tracking-wider text-[#44403C]">Positioning Strategy Brief</span>
                      <span className="px-2.5 py-0.5 rounded-md text-[10px] font-mono font-semibold border bg-[#ECFDF5] text-[#047857] border-[#A7F3D0]">
                        STATE: {(currentData.positioning.state || 'Unavailable').toUpperCase()}
                      </span>
                    </div>
                    <h3 className="text-lg font-bold text-[#1C1917] leading-snug">
                      {currentData.decision.selected_option}
                    </h3>
                    <p className="text-xs text-[#44403C]">Submitted goal: {currentData.goalStatement}</p>
                  </div>

                  <div className="flex items-center gap-2 shrink-0 no-print">
                    <button
                      type="button"
                      onClick={handleCopy}
                      className="px-3 py-1.5 rounded-xl bg-white hover:bg-[#F7F5F0] border border-[#E0DACE] text-[#44403C] hover:text-[#1C1917] text-xs font-medium transition-all flex items-center gap-1.5 shadow-xs"
                      title="Copy Markdown"
                    >
                      {copied ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5 text-[#44403C]" />}
                      <span>{copied ? 'Copied!' : 'Copy'}</span>
                    </button>

                    <button
                      type="button"
                      onClick={handleExportMd}
                      className="px-3 py-1.5 rounded-xl bg-[#1C1917] hover:bg-[#44403C] text-white text-xs font-medium transition-all flex items-center gap-1.5 shadow-sm"
                      title="Download Markdown Report"
                    >
                      <FileText className="w-3.5 h-3.5" />
                      <span>Report (.md)</span>
                    </button>

                    {/* Explicit Dismiss / Clear Button */}
                    <button
                      type="button"
                      onClick={() => setCurrentData(null)}
                      className="p-1.5 rounded-xl bg-white hover:bg-[#F7F5F0] border border-[#E0DACE] text-[#44403C] hover:text-[#1C1917] transition-all ml-1"
                      title="Dismiss Result / Return to Empty Screen"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>
                </div>

                {/* Metric Strip (Clean Wrapping Grid) */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <div className="bg-[#F7F5F0]/90 border border-[#E0DACE] rounded-xl p-3.5 space-y-1">
                    <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Selected Strategy</div>
                    <div className="text-xs font-semibold text-[#1C1917] leading-snug break-words">
                      {currentData.decision.selected_option}
                    </div>
                  </div>

                  <div className="bg-[#F7F5F0]/90 border border-[#E0DACE] rounded-xl p-3.5 space-y-1">
                    <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Decision Confidence</div>
                    <div className="text-xs font-semibold text-[#1C1917]">
                      {currentData.decision.confidence}
                    </div>
                  </div>

                  <div className="bg-[#F7F5F0]/90 border border-[#E0DACE] rounded-xl p-3.5 space-y-1">
                    <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Decision ID</div>
                    <div className="text-[11px] font-mono text-[#44403C] break-all">
                      {currentData.decision.id}
                    </div>
                  </div>

                  <div className="bg-[#F7F5F0]/90 border border-[#E0DACE] rounded-xl p-3.5 space-y-1">
                    <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Reasoning Source</div>
                    <div className="text-[11px] font-mono text-[#44403C] font-medium break-all">
                      {currentData.decision.reasoning_source}
                    </div>
                  </div>
                </div>

                {/* Positioning Statement */}
                <div className="space-y-1.5">
                  <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Positioning Statement</div>
                  <div className="p-4 rounded-xl bg-[#FDFBF7] border-l-4 border-[#D97757] border border-[#E7E2D8] text-xs text-[#1C1917] font-medium leading-relaxed">
                    {currentData.positioning.statement}
                  </div>
                </div>

                {/* Rationale & Risks */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div className="space-y-1.5 flex flex-col">
                    <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Strategic Rationale</div>
                    <div className="p-3.5 rounded-xl bg-[#F7F5F0]/90 border border-[#E0DACE] text-xs text-[#44403C] leading-relaxed flex-1">
                      {currentData.decision.rationale}
                    </div>
                  </div>

                  <div className="space-y-1.5 flex flex-col">
                    <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Identified Risks</div>
                    <div className="p-3.5 rounded-xl bg-[#F7F5F0]/90 border border-[#E0DACE] text-xs text-[#44403C] leading-relaxed flex-1">
                      {currentData.decision.risks}
                    </div>
                  </div>
                </div>

                {/* Knowledge Stream */}
                <div className="space-y-2.5 pt-3 border-t border-[#E7E2D8]">
                  <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Generated Knowledge Summary</div>
                  <p className="text-xs text-[#44403C]">{adaptEvidence('run', currentData).note}</p>
                  <div className="space-y-2">
                    {currentData.knowledge_units.map((ku, i) => (
                      <div key={i} className="p-3 rounded-xl bg-[#F7F5F0]/90 border border-[#E0DACE] flex items-center justify-between text-xs text-[#44403C] gap-3">
                        <span className="font-normal text-[#1C1917] leading-relaxed flex-1">{ku.content}</span>
                        <span className="font-mono text-[10px] uppercase text-[#44403C] border border-[#E0DACE] bg-white px-2 py-0.5 rounded-md shrink-0 font-semibold">
                          {ku.class} / {ku.confidence}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

              </div>
            )}
          </div>
        )}

        {activeTab === 'studio' && (
          <ContentStudio
            canExecute={canExecute}
            canReview={canReview}
            userRole={role}
            onResult={refreshHistory}
            onReviewUpdated={updateReview}
          />
        )}

        {/* Tab 2: Decision History View */}
        {activeTab === 'chat' && (
          <div className="max-w-6xl w-full min-w-0 mx-auto px-6 py-6">
            <ChatPanel onResult={refreshHistory} canExecute={canExecute} />
          </div>
        )}

        {activeTab === 'history' && (
          <div className="flex-1 max-w-4xl w-full mx-auto px-6 py-8 space-y-4">
            <h3 className="text-sm font-semibold text-[#1C1917]">
              Execution History ({historyTotal !== null ? `${history.length} of ${historyTotal}` : history.length})
            </h3>
            {history.length === 0 && !historyError && !historyLoading ? (
              <div className="p-8 text-center bg-white/80 rounded-2xl border border-[#E7E2D8] text-xs text-[#44403C]">
                No decision runs executed yet. Run a goal in the workbench to record history.
              </div>
            ) : (
              <div className="space-y-3">
                {history.map((item, idx) => (
                  <div key={item.decision?.id || idx} className="p-5 rounded-2xl bg-white/80 border border-[#E7E2D8] space-y-3 shadow-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-bold text-[#1C1917]">{item.decision.selected_option}</span>
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
                        <span className="px-2 py-0.5 rounded bg-[#F2EEE7] text-[#44403C] border border-[#E0DACE]">
                          {item.workflow_type}
                        </span>
                        <span className={`px-2 py-0.5 rounded border ${
                          item.decision.review_status === 'approved'
                            ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                            : item.decision.review_status === 'rejected'
                              ? 'bg-red-50 text-red-800 border-red-200'
                              : item.decision.review_status === 'pending'
                                ? 'bg-amber-50 text-amber-900 border-amber-300'
                                : 'bg-[#F7F5F0] text-[#44403C] border-[#E0DACE]'
                        }`}>
                          {item.decision.review_status}
                        </span>
                        {item.decision.escalated && (
                          <span className="px-2 py-0.5 rounded bg-red-50 text-red-800 border border-red-200 font-semibold">
                            escalated
                          </span>
                        )}
                        <span className="text-[#44403C]">{item.timestamp}</span>
                      </div>
                    </div>
                    <button onClick={() => openSaved(item)} className="text-xs text-[#44403C] underline">Open saved result</button>
                    <p className="text-xs text-[#44403C] bg-[#F7F5F0] p-3 rounded-xl border border-[#E0DACE] leading-relaxed">
                      "{item.positioning?.statement || item.reply || item.answer || item.deliverable?.title || item.deliverable?.subject_line || item.deliverable?.topic_hook || 'Original result unavailable for this record.'}"
                    </p>
                  </div>
                ))}
                {historyHasMore && (
                  <div className="pt-2 text-center">
                    <button
                      type="button"
                      onClick={loadMoreHistory}
                      disabled={historyLoadingMore}
                      className="px-4 py-2 rounded-xl border border-[#D4D1C7] bg-white hover:bg-[#F2EEE7] text-xs font-medium text-[#1C1917] disabled:opacity-50"
                    >
                      {historyLoadingMore ? 'Loading…' : 'Load more decisions'}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* Tab 4: On-demand Executive Digest (M5) */}
        {activeTab === 'digest' && (
          <div className="flex-1 max-w-4xl w-full mx-auto px-6 py-8 space-y-6">

            <div className="flex items-center justify-between gap-3 no-print">
              <div>
                <h3 className="text-sm font-semibold text-[#1C1917]">Competitor Intelligence Digest</h3>
                <p className="text-[11px] text-[#44403C]">
                  Fans out to all 5 agents in parallel over {network?.total_facts ?? '—'} source-linked records. This digest runs only when requested.
                </p>
              </div>
              <div className="flex items-center gap-2">
                {digest && (
                  <button
                    onClick={() => window.print()}
                    className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border border-[#E0DACE] bg-white text-[#44403C] hover:text-[#1C1917] hover:bg-[#F2EEE7] transition-all"
                  >
                    <Printer className="w-3.5 h-3.5" /> Save PDF
                  </button>
                )}
                <button
                  onClick={runDigest}
                  disabled={digestLoading || !canExecute}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold bg-[#1C1917] text-white shadow-xs hover:bg-[#44403C] disabled:opacity-60 transition-all"
                >
                  {digestLoading
                    ? <><RefreshCw className="w-3.5 h-3.5 animate-spin" /> Synthesizing…</>
                    : <><Sparkles className="w-3.5 h-3.5" /> {digest ? 'Regenerate' : 'Generate Digest'}</>}
                </button>
              </div>
            </div>

            {digestError && (
              <div role="alert" className="p-3.5 rounded-xl bg-[#FEF2F2] border border-[#FECACA] text-xs text-[#B91C1C] flex items-center gap-2 no-print">
                <AlertCircle className="w-4 h-4 shrink-0" /> {digestError}
              </div>
            )}

            {/* Printable executive report */}
            <div id="digest-report" className="space-y-6">
              {digestLoading && <p role="status" className="text-xs">Waiting for five agent briefs and the digest synthesis…</p>}
              {digest && (
                <>
                  {digest.notice && (
                    <div role="status" className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 flex items-start gap-2">
                      <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                      <span>{digest.notice}</span>
                    </div>
                  )}
                  {digest.grounding && (
                    <div className="inline-flex items-center gap-2 px-3 py-1 rounded-lg bg-[#F7F5F0] border border-[#E0DACE] text-[11px] font-mono text-[#1C1917]">
                      <span>Grounding:</span>
                      <span className="font-semibold">
                        {typeof digest.grounding.verified === 'boolean'
                          ? (digest.grounding.verified ? 'verified' : 'flagged')
                          : (digest.grounding.status || 'checked')}
                      </span>
                    </div>
                  )}
                  <ExecutionDetails metrics={digest.metrics} />
                  <div className="p-5 rounded-2xl bg-white/80 border border-[#E7E2D8] space-y-3">
                    <div className="flex items-start justify-between gap-4">
                      <h4 className="text-base font-semibold text-[#1C1917] leading-snug">{digest.headline}</h4>
                      <span className="text-[10px] font-mono text-[#44403C] shrink-0 mt-1">
                        {new Date(digest.generated_at).toLocaleDateString()}
                      </span>
                    </div>
                    <p className="text-xs text-[#44403C] leading-relaxed">{digest.executive_summary}</p>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="space-y-1.5">
                      <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Competitor Movements</div>
                      <ul className="p-3.5 rounded-xl bg-[#F7F5F0]/90 border border-[#E0DACE] space-y-2">
                        {digest.competitor_movements.map((m, i) => (
                          <li key={i} className="text-xs text-[#44403C] leading-relaxed flex gap-2">
                            <span className="text-[#44403C] font-bold">›</span>{m}
                          </li>
                        ))}
                      </ul>
                    </div>
                    <div className="space-y-1.5">
                      <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Recommended Actions</div>
                      <ul className="p-3.5 rounded-xl bg-[#F7F5F0]/90 border border-[#E0DACE] space-y-2">
                        {digest.recommended_actions.map((a, i) => (
                          <li key={i} className="text-xs text-[#44403C] leading-relaxed flex gap-2">
                            <span className="text-[#44403C] font-bold">›</span>{a}
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>

                  <div className="space-y-2.5">
                    <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">
                      Specialist Agent Briefs ({digest.agent_briefs.length})
                    </div>
                    <div className="space-y-2">
                      {digest.agent_briefs.map((b) => (
                        <div key={b.agent} className="p-4 rounded-xl bg-white/80 border border-[#E7E2D8] space-y-1.5">
                          <div className="flex items-center justify-between gap-3">
                            <span className="text-xs font-bold text-[#1C1917]">{b.headline}</span>
                            <span className="font-mono text-[10px] uppercase text-[#44403C] border border-[#E0DACE] bg-[#F7F5F0] px-2 py-0.5 rounded-md shrink-0">
                              {b.agent.replace('_', ' ')} / {b.confidence}
                            </span>
                          </div>
                          <p className="text-xs text-[#44403C] leading-relaxed">{b.finding}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                </>
              )}

              {/* Link network — grounded, renders with or without a synthesized digest */}
              <div className="space-y-2.5">
                <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">Competitor Link Network</div>
                {networkError && <p role="alert" className="text-xs text-red-700">{networkError} <button onClick={() => setNetworkVersion((n) => n + 1)}>Retry network</button></p>}
                {network
                  ? <CompetitorNetwork network={network} />
                  : !networkError && <div role="status" className="p-8 text-center bg-white/80 rounded-2xl border border-[#E7E2D8] text-xs text-[#44403C]">Loading source-linked competitor network…</div>}
              </div>

              {digest && (
                <div className="space-y-2.5 pt-3 border-t border-[#E7E2D8]">
                  <div className="text-xs font-semibold uppercase tracking-wider text-[#44403C]">
                    Grounded Sources ({digest.citations.length})
                  </div>
                  <p className="text-[11px] text-[#44403C]">
                    Every citation below is a stored knowledge unit with its scraped source URL — never model output.
                  </p>
                  <div className="space-y-1 max-h-72 overflow-y-auto print-expand">
                    {digest.citations.map((c, i) => {
                      const href = safeHttpUrl(c.source_url);
                      return (
                      <div key={i} className="p-2.5 rounded-lg bg-[#F7F5F0]/90 border border-[#E0DACE] flex items-center justify-between gap-3 text-[11px]">
                        <span className="font-medium text-[#1C1917] shrink-0">{c.organization}</span>
                        <span className="font-mono text-[10px] uppercase text-[#44403C] shrink-0">{c.knowledge_class}</span>
                        {href ? (
                          <a href={href} target="_blank" rel="noopener noreferrer"
                             className="font-mono text-[10px] text-[#44403C] hover:underline truncate text-right flex-1">
                            {href}
                          </a>
                        ) : (
                          <span className="font-mono text-[10px] text-[#78716C] truncate text-right flex-1">Unavailable</span>
                        )}
                      </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>

            {!digest && !digestLoading && (
              <div className="p-8 text-center bg-white/80 rounded-2xl border border-[#E7E2D8] text-xs text-[#44403C] no-print">
                Generate the digest to fan out across all 5 agents and synthesize the executive brief.
              </div>
            )}
          </div>
        )}

        {/* Tab 3: Knowledge Base View */}
        {activeTab === 'knowledge' && (
          <div className="flex-1 max-w-4xl w-full mx-auto px-6 py-8 space-y-4">
            <h3 className="text-sm font-semibold text-[#1C1917]">Generated Knowledge Summary</h3>
            {currentData ? (
              <div className="space-y-2">
                {currentData.knowledge_units.map((ku, i) => (
                  <div key={i} className="p-4 rounded-2xl bg-white/80 border border-[#E7E2D8] flex items-center justify-between text-xs text-[#1C1917]">
                    <span className="flex-1 leading-relaxed">{ku.content}</span>
                    <span className="font-mono text-[10px] font-semibold text-[#44403C] border border-[#E0DACE] bg-[#F7F5F0] px-2 py-0.5 rounded-md ml-4 shrink-0 uppercase">
                      {ku.class} ({ku.confidence})
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="p-8 text-center bg-white/80 rounded-2xl border border-[#E7E2D8] text-xs text-[#44403C]">
                Run an agent to inspect its generated knowledge summary. This is not the original retrieved corpus or admitted memory.
              </div>
            )}
          </div>
        )}

        {activeTab === 'integrations' && (
          <IntegrationsPanel role={role} tenantId={tenantId} organization={organization} />
        )}

        {activeTab === 'account' && (
          <AccountPanel
            username={username}
            role={role}
            tenantId={tenantId}
            organization={organization}
            onSessionExpired={handleSessionExpired}
          />
        )}

        {activeTab === 'users' && isAdmin && (
          <UsersAdminPanel
            role={role}
            currentUsername={username}
            tenantId={tenantId}
            organization={organization}
            onSessionExpired={handleSessionExpired}
          />
        )}

      </main>
    </div>
  );
}
