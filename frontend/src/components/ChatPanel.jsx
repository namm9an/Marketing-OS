import React, { useState, useEffect, useRef } from 'react';
import { apiJson } from '../lib/api';
import { safeHttpUrl } from '../lib/presentation';
import { useRequestScope } from '../lib/useRequestScope';
import { AGENTS } from '../lib/agents';
import ExecutionDetails from './ExecutionDetails';
import {
  Send, Loader2, Brain, Database, Link2, ChevronDown, ChevronRight,
  Users, AlertTriangle, Check, X,
} from 'lucide-react';

/** Specialist chat, source recall, pair comparison, and scoped memory. */

const label = (id) => AGENTS.find((a) => a.id === id)?.label ?? id;

/** `/triage branding pr How do we answer X` -> { agents, message }. Null if not a bridge. */
export function parseTriage(raw) {
  const text = (raw || '').trim();
  if (!/^\/triage(?:\s|$)/i.test(text)) return null;
  const rest = text.slice('/triage'.length).trim();
  const parts = rest.split(/\s+/);
  const ids = new Set(AGENTS.map((a) => a.id));
  const agents = [];
  let i = 0;
  while (i < parts.length && agents.length < 2 && ids.has(parts[i])) {
    agents.push(parts[i]);
    i += 1;
  }
  const message = parts.slice(i).join(' ');
  return { agents, message };
}

const Pill = ({ tone = 'slate', children }) => {
  const tones = {
    slate: 'bg-[#F2EEE7] text-[#44403C]',
    green: 'bg-emerald-50 text-emerald-700',
    amber: 'bg-amber-50 text-amber-700',
    accent: 'bg-[#1C1917]/10 text-[#44403C]',
  };
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-medium ${tones[tone]}`}>
      {children}
    </span>
  );
};

/** What an answer was built from. Collapsed by default — available, not shouted. */
function RecallDisclosure({ recall, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen);
  if (!recall) return null;
  const memories = recall.memories || [];
  const facts = recall.facts || [];
  const graph = recall.graph || [];

  return (
    <div className="mt-2 border-t border-[#E7E2DA] pt-2">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 text-[11px] text-[#44403C] hover:text-[#1C1917] transition-colors"
      >
        {open ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
        built from {memories.length} note{memories.length === 1 ? '' : 's'} · {facts.length} sourced fact{facts.length === 1 ? '' : 's'}
        {graph.length > 0 && ` · ${graph.length} via graph`}
      </button>

      {open && (
        <div className="mt-2 space-y-2">
          {memories.length > 0 && (
            <div>
              <div className="flex items-center gap-1.5 text-[10px] font-semibold text-[#44403C] uppercase tracking-wide mb-1">
                <Brain className="w-3 h-3" /> Remembered
              </div>
              {memories.map((m) => (
                <div key={m.id} className="text-[11px] text-[#44403C] bg-[#FAF9F7] rounded-lg px-2 py-1.5 mb-1">
                  <Pill tone="accent">{m.namespace}</Pill>{' '}
                  <Pill>{m.tier}</Pill>
                  <div className="mt-1">{m.content}</div>
                </div>
              ))}
            </div>
          )}

          {facts.length > 0 && (
            <div>
              <div className="flex items-center gap-1.5 text-[10px] font-semibold text-[#44403C] uppercase tracking-wide mb-1">
                <Database className="w-3 h-3" /> Grounded facts
              </div>
              {facts.map((f, i) => {
                const href = safeHttpUrl(f.source_url);
                return (
                <div key={i} className="text-[11px] text-[#44403C] bg-[#FAF9F7] rounded-lg px-2 py-1.5 mb-1">
                  <Pill>{f.organization}</Pill>
                  <div className="mt-1">{f.content}</div>
                  {href && (
                    <a
                      href={href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 mt-1 text-[10px] text-[#44403C] hover:underline break-all"
                    >
                      <Link2 className="w-2.5 h-2.5 shrink-0" />
                      {href}
                    </a>
                  )}
                </div>
                );
              })}
            </div>
          )}

          {graph.length > 0 && (
            <div>
              <div className="text-[10px] font-semibold text-[#44403C] uppercase tracking-wide mb-1">
                Graph paths
              </div>
              {graph.map((p, i) => (
                <div key={i} className="text-[11px] font-mono text-[#44403C] bg-[#FAF9F7] rounded-lg px-2 py-1 mb-1 break-all">
                  {Array.isArray(p.path) ? p.path.join(' → ') : JSON.stringify(p)}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Whether the turn became memory, and why. Shown rather than done silently. */
function MemoryVerdict({ verdict }) {
  if (!verdict || typeof verdict.admitted === 'undefined') return null;
  return verdict.admitted ? (
    <div className="mt-2 flex items-center gap-1.5 text-[11px] text-emerald-700">
      <Check className="w-3 h-3 shrink-0" />
      remembered as <Pill tone="green">{verdict.category}</Pill>
      <Pill tone="green">{verdict.tier}</Pill>
    </div>
  ) : (
    <div className="mt-2 flex items-center gap-1.5 text-[11px] text-[#44403C]">
      <X className="w-3 h-3 shrink-0" />
      not remembered — {verdict.reason}
    </div>
  );
}

const SOCIAL_PERSONA_OPTIONS = [
  ['', 'Default persona'],
  ['enterprise_cto', 'Enterprise CTO'],
  ['ml_infra_engineer', 'ML Infra Engineer'],
  ['startup_founder', 'Startup Founder'],
  ['dev_community', 'Dev Community'],
  ['procurement_buyer', 'Procurement Buyer'],
  ['sovereign_govt_buyer', 'Sovereign Govt Buyer'],
];

const SOCIAL_FORMAT_OPTIONS = [
  ['', 'Default format'],
  ['blog_technical', 'Technical Blog'],
  ['blog_promotional', 'Promotional Blog'],
  ['email_promotional', 'Promotional Email'],
  ['social_linkedin', 'LinkedIn Post'],
  ['social_x_thread', 'X Thread'],
];

function TurnBadges({ data }) {
  if (!data?.notice && !data?.escalated) return null;
  return (
    <div className="mt-2 space-y-1.5">
      {data.notice && (
        <div role="status" className="text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
          {data.notice}
        </div>
      )}
      {data.escalated && (
        <div className="inline-flex items-center gap-1.5 text-[11px] text-red-900 bg-red-50 border border-red-200 rounded-lg px-2.5 py-1">
          <AlertTriangle className="w-3 h-3 shrink-0" />
          <span>Escalated for review{data.escalation_reason ? `: ${data.escalation_reason}` : ''}</span>
        </div>
      )}
    </div>
  );
}

/** The bridge result: two views kept apart, then merged, with tensions kept visible. */
function TriageResult({ data }) {
  return (
    <div className="space-y-3">
      <TurnBadges data={data} />
      <ExecutionDetails metrics={data.metrics} />
      <div className="flex items-center gap-2 text-[11px] text-[#44403C]">
        <Users className="w-3.5 h-3.5" />
        <span>bridged in</span>
        <Pill tone="accent">{data.namespace}</Pill>
      </div>

      {/* Each agent reasoned alone. Shown side by side, with its OWN recall, so the
          two are visibly briefed differently rather than sharing one context. */}
      <div className="grid md:grid-cols-2 gap-3">
        {(data.views || []).map((v) => (
          <div key={v.agent} className="border border-[#E7E2DA] rounded-xl p-3 bg-white">
            <div className="text-[11px] font-semibold text-[#1C1917] mb-1.5">{label(v.agent)}</div>
            <div className="text-[13px] text-[#44403C] leading-relaxed whitespace-pre-wrap">{v.view}</div>
            <RecallDisclosure recall={v.recall} />
          </div>
        ))}
      </div>

      <div className="border border-[#D97757]/30 bg-[#1C1917]/5 rounded-xl p-3">
        <div className="text-[11px] font-semibold text-[#44403C] uppercase tracking-wide mb-1.5">Merged</div>
        <div className="text-[14px] text-[#1C1917] leading-relaxed whitespace-pre-wrap">{data.answer}</div>
      </div>

      {(data.tensions || []).length > 0 && (
        <div className="border border-amber-200 bg-amber-50 rounded-xl p-3">
          <div className="flex items-center gap-1.5 text-[11px] font-semibold text-amber-800 uppercase tracking-wide mb-1.5">
            <AlertTriangle className="w-3.5 h-3.5" /> Where they disagree
          </div>
          <ul className="space-y-1">
            {data.tensions.map((t, i) => (
              <li key={i} className="text-[13px] text-amber-900 leading-relaxed">• {t}</li>
            ))}
          </ul>
        </div>
      )}

      {(data.agreements || []).length > 0 && (
        <div className="border border-[#E7E2DA] rounded-xl p-3 bg-white">
          <div className="text-[11px] font-semibold text-[#44403C] uppercase tracking-wide mb-1.5">Both agree</div>
          <ul className="space-y-1">
            {data.agreements.map((a, i) => (
              <li key={i} className="text-[13px] text-[#44403C] leading-relaxed">• {a}</li>
            ))}
          </ul>
        </div>
      )}

      {data.recommended_action && (
        <div className="text-[13px] text-[#1C1917]">
          <span className="font-semibold">Next step: </span>{data.recommended_action}
        </div>
      )}

      <MemoryVerdict verdict={data.memory} />
    </div>
  );
}

/** Namespace-scoped memory. The isolation boundary, made clickable. */
function MemoryInspector({ agent }) {
  const [scope, setScope] = useState('own');
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const request = useRequestScope();

  const partner = agent === 'branding' ? 'pr' : 'branding';
  const query = scope === 'own' ? `agent=${agent}` : `agents=${agent},${partner}`;

  useEffect(() => {
    const pending = request.begin();
    setLoading(true);
    setData(null);
    setError(null);
    apiJson(`/api/memory?${query}`, { signal: pending.signal })
      .then((result) => { if (pending.isCurrent()) setData({ ...result, query }); })
      .catch((err) => { if (pending.isCurrent() && err.name !== 'AbortError') setError(err.message); })
      .finally(() => { if (pending.isCurrent()) setLoading(false); });
    return request.cancel;
  }, [query, request]);

  return (
    <div className="border border-[#E7E2DA] rounded-xl bg-white p-3">
      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#1C1917] mb-2">
        <Brain className="w-3.5 h-3.5" /> Memory
      </div>

      <div className="flex flex-wrap gap-1 mb-2">
        {[
          { id: 'own', text: `agent:${agent}` },
          { id: 'joint', text: `triage:${[agent, partner].sort().join('+')}` },
        ].map((t) => (
          <button
            key={t.id}
            onClick={() => setScope(t.id)}
            aria-pressed={scope === t.id}
            className={`px-2 py-1 rounded-lg text-[10px] font-mono transition-all ${
              scope === t.id ? 'bg-[#1C1917] text-white' : 'bg-[#F2EEE7] text-[#44403C] hover:bg-[#E7E2DA]'
            }`}
          >
            {t.text}
          </button>
        ))}
      </div>

      {loading && <div role="status" className="text-[11px] text-[#44403C]">Loading memory…</div>}
      {error && <div role="alert" className="text-xs text-red-700">{error}</div>}

      {!loading && data?.query === query && (
        <>
          <div className="text-[10px] text-[#44403C] mb-1.5">
            {(data.memories || []).length} memor{(data.memories || []).length === 1 ? 'y' : 'ies'} in this namespace
          </div>
          {(data.memories || []).length === 0 ? (
            <div className="text-[11px] text-[#44403C] italic">
              empty — nothing has been promoted here
            </div>
          ) : (
            <div className="space-y-1.5 max-h-64 overflow-y-auto">
              {data.memories.map((m) => (
                <div key={m.id} className="text-[11px] text-[#44403C] bg-[#FAF9F7] rounded-lg px-2 py-1.5">
                  <Pill>{m.tier}</Pill>{' '}
                  {m.provenance && <Pill tone="accent">{m.provenance}</Pill>}
                  <div className="mt-1">{m.content}</div>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** On-demand saved thread browser — never fetches on mount. */
function SavedThreadsPanel({ agent, onSelectThread, onNewThread }) {
  const [open, setOpen] = useState(false);
  const [threads, setThreads] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const request = useRequestScope();

  useEffect(() => {
    if (!open) return undefined;
    const pending = request.begin();
    setLoading(true);
    setError(null);
    apiJson(`/api/chat/threads?agent=${encodeURIComponent(agent)}`, { signal: pending.signal })
      .then((res) => {
        if (pending.isCurrent()) setThreads(Array.isArray(res?.threads) ? res.threads : []);
      })
      .catch((err) => {
        if (pending.isCurrent() && err.name !== 'AbortError') setError(err.message);
      })
      .finally(() => {
        if (pending.isCurrent()) setLoading(false);
      });
    return request.cancel;
  }, [open, agent, request]);

  return (
    <div className="border border-[#E7E2DA] rounded-xl bg-white p-3 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="flex items-center gap-1.5 text-[11px] font-semibold text-[#1C1917]"
        >
          {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
          Saved threads
        </button>
        <button
          type="button"
          onClick={onNewThread}
          className="text-[10px] font-mono text-[#44403C] hover:text-[#1C1917] underline"
        >
          New thread
        </button>
      </div>
      {open && (
        <div className="space-y-1.5">
          {loading && <div role="status" className="text-[11px] text-[#44403C]">Loading threads…</div>}
          {error && <div role="alert" className="text-[11px] text-red-700">{error}</div>}
          {!loading && !error && threads.length === 0 && (
            <div className="text-[11px] text-[#44403C] italic">No saved threads for {label(agent)}.</div>
          )}
          {!loading && threads.length > 0 && (
            <div className="space-y-1 max-h-48 overflow-y-auto">
              {threads.map((th) => (
                <button
                  key={th.id}
                  type="button"
                  onClick={() => onSelectThread(th.id)}
                  className="w-full text-left px-2 py-1.5 rounded-lg bg-[#FAF9F7] hover:bg-[#F2EEE7] text-[11px] text-[#1C1917] truncate"
                >
                  {th.title || th.id}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function ChatPanel({ onResult, canExecute = true }) {
  const [agent, setAgent] = useState('branding');
  const [input, setInput] = useState('');
  const [turns, setTurns] = useState([]);
  const [threadId, setThreadId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [memoryKey, setMemoryKey] = useState(0);
  const [socialPersona, setSocialPersona] = useState('');
  const [socialFormat, setSocialFormat] = useState('');
  const [saveStandingRule, setSaveStandingRule] = useState(false);
  const endRef = useRef(null);
  const request = useRequestScope();

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'auto', block: 'nearest' }); }, [turns, busy]);

  // Switching agent starts a new conversation: a thread is pinned to one namespace,
  // so carrying thread_id across would file one agent's history under another's.
  const switchAgent = (id) => {
    request.cancel();
    setBusy(false);
    setAgent(id);
    setInput('');
    setTurns([]);
    setThreadId(null);
    setError(null);
    setSocialPersona('');
    setSocialFormat('');
    setSaveStandingRule(false);
  };

  const loadThread = async (selectedId) => {
    const pending = request.begin();
    setBusy(true);
    setError(null);
    try {
      const data = await apiJson(`/api/chat/thread/${encodeURIComponent(selectedId)}`, { signal: pending.signal });
      if (!pending.isCurrent()) return;
      const loaded = (Array.isArray(data?.turns) ? data.turns : []).map((turn) => (
        turn.role === 'user'
          ? { role: 'user', text: turn.content }
          : {
            role: 'agent',
            agent: turn.agent || agent,
            data: {
              reply: turn.content,
              recall: {
                memories: turn.recalled_memories || [],
                facts: turn.recalled_facts || [],
                graph: [],
              },
            },
          }
      ));
      setThreadId(selectedId);
      setTurns(loaded);
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') setError(err.message);
    } finally {
      if (pending.isCurrent()) setBusy(false);
    }
  };

  const send = async () => {
    const raw = input.trim();
    if (!raw || busy || !canExecute) return;

    const bridge = parseTriage(raw);
    if (bridge && (bridge.agents.length !== 2 || new Set(bridge.agents).size !== 2 || !bridge.message)) {
      setError('usage: /triage <agent> <agent> <question> — two different agents, then the question');
      return;
    }

    setError(null);
    setBusy(true);
    setInput('');
    setTurns((t) => [...t, { role: 'user', text: bridge ? bridge.message : raw, bridge: bridge?.agents }]);
    const pending = request.begin();

    const chatBody = { agent, message: raw, thread_id: threadId };
    if (agent === 'social') {
      if (socialPersona) chatBody.audience_persona = socialPersona;
      if (socialFormat) chatBody.content_type = socialFormat;
      if (saveStandingRule) chatBody.save_standing_rule = true;
    }

    try {
      const data = await apiJson(bridge ? '/api/triage' : '/api/chat', {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify(
          bridge
            ? { agents: bridge.agents, message: bridge.message, thread_id: null }
            : chatBody,
        ),
      });
      if (!pending.isCurrent()) return;

      if (bridge) {
        setTurns((t) => [...t, { role: 'triage', data }]);
      } else {
        setThreadId(data.thread_id);
        setTurns((t) => [...t, { role: 'agent', agent: data.agent, data }]);
      }
      setMemoryKey((k) => k + 1);   // memory may have changed; re-read it
      onResult?.(data);
    } catch (e) {
      if (pending.isCurrent() && e.name !== 'AbortError') setError(e.message);
    } finally {
      if (pending.isCurrent()) setBusy(false);
    }
  };

  const draft = parseTriage(input);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_280px] min-w-0 gap-4">
      <div className="flex flex-col min-w-0 min-h-0">
        {/* Agent rail */}
        <div className="flex flex-wrap gap-1.5 mb-3">
          {AGENTS.map(({ id, label: text, Icon }) => (
            <button
              key={id}
              onClick={() => switchAgent(id)}
              aria-pressed={agent === id}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium transition-all ${
                agent === id
                  ? 'bg-[#1C1917] text-white shadow-xs'
                  : 'text-[#44403C] hover:bg-[#F2EEE7] hover:text-[#1C1917]'
              }`}
            >
              <Icon className="w-3.5 h-3.5 shrink-0" />
              {text}
            </button>
          ))}
        </div>

        {/* Transcript */}
        <div className="flex-1 min-h-[320px] max-h-[60vh] overflow-y-auto space-y-3 pr-1">
          {turns.length === 0 && (
            <div className="text-[13px] text-[#44403C] border border-dashed border-[#E7E2DA] rounded-xl p-4">
              Talking to <span className="font-medium text-[#1C1917]">{label(agent)}</span>. It reads the shared
              corpus, its own memory, and any joint memory it belongs to — nothing else.
              <div className="mt-2 font-mono text-[11px] text-[#44403C]">
                /triage branding pr How do we answer the Nebius price cut?
              </div>
              <div className="mt-1">bridges two agents onto one question without their memories mixing.</div>
            </div>
          )}

          {turns.map((t, i) => {
            if (t.role === 'user') {
              return (
                <div key={i} className="flex justify-end">
                  <div className="max-w-[80%] bg-[#F2EEE7] rounded-xl px-3 py-2">
                    {t.bridge && (
                      <div className="text-[10px] text-[#44403C] font-medium mb-0.5">
                        /triage {t.bridge.join(' ')}
                      </div>
                    )}
                    <div className="text-[13px] text-[#1C1917]">{t.text}</div>
                  </div>
                </div>
              );
            }
            if (t.role === 'triage') return <TriageResult key={i} data={t.data} />;
            return (
              <div key={i} className="border border-[#E7E2DA] rounded-xl p-3 bg-white">
                <div className="text-[11px] font-semibold text-[#1C1917] mb-1.5">{label(t.agent)}</div>
                <div className="text-[14px] text-[#1C1917] leading-relaxed whitespace-pre-wrap">{t.data.reply}</div>
                <TurnBadges data={t.data} />
                <ExecutionDetails metrics={t.data.metrics} />
                <RecallDisclosure recall={t.data.recall} />
                <MemoryVerdict verdict={t.data.memory} />
              </div>
            );
          })}

          {busy && (
            <div role="status" className="flex items-center gap-2 text-[12px] text-[#44403C]">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Waiting for the selected workflow to return…
            </div>
          )}
          <div ref={endRef} />
        </div>

        {error && (
          <div role="alert" className="mt-2 text-[12px] text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
            {error}
          </div>
        )}

        {/* Composer */}
        <div className="mt-3 space-y-2">
          {!canExecute && (
            <p className="text-[11px] text-[#44403C]">Read-only viewer role — sending chat messages is disabled.</p>
          )}
          {agent === 'social' && (
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <label className="sr-only" htmlFor="chat-social-persona">Audience Persona</label>
              <select
                id="chat-social-persona"
                value={socialPersona}
                onChange={(e) => setSocialPersona(e.target.value)}
                className="rounded-lg border border-[#E7E2DA] bg-white px-2 py-1 text-[11px] text-[#1C1917]"
              >
                {SOCIAL_PERSONA_OPTIONS.map(([val, text]) => (
                  <option key={val || 'default'} value={val}>{text}</option>
                ))}
              </select>
              <label className="sr-only" htmlFor="chat-social-format">Content Format</label>
              <select
                id="chat-social-format"
                value={socialFormat}
                onChange={(e) => setSocialFormat(e.target.value)}
                className="rounded-lg border border-[#E7E2DA] bg-white px-2 py-1 text-[11px] text-[#1C1917]"
              >
                {SOCIAL_FORMAT_OPTIONS.map(([val, text]) => (
                  <option key={val || 'default'} value={val}>{text}</option>
                ))}
              </select>
              <label className="inline-flex items-center gap-1.5 text-[#44403C] cursor-pointer">
                <input
                  type="checkbox"
                  checked={saveStandingRule}
                  onChange={(e) => setSaveStandingRule(e.target.checked)}
                />
                <span>Save as standing voice rule</span>
              </label>
            </div>
          )}
          {draft && draft.agents.length === 2 && (
            <div className="mb-1.5 text-[11px] text-[#44403C]">
              bridging <span className="font-medium">{draft.agents.map(label).join(' + ')}</span> — they answer
              separately, then merge
            </div>
          )}
          <div className="flex gap-2">
            <textarea
              aria-label="Message to agent or triage command"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
              }}
              disabled={!canExecute}
              rows={2}
              placeholder={`Ask ${label(agent)}, or type /triage to bridge two agents…`}
              className="flex-1 min-w-0 resize-none border border-[#E7E2DA] rounded-xl px-3 py-2 text-[13px] text-[#1C1917] placeholder:text-[#44403C] focus:outline-none focus:ring-2 focus:ring-[#D97757]/30 disabled:opacity-50"
            />
            <button
              aria-label="Send message"
              onClick={send}
              disabled={busy || !canExecute || !input.trim()}
              className="px-4 rounded-xl bg-[#1C1917] text-white disabled:opacity-40 disabled:cursor-not-allowed hover:opacity-90 transition-all"
            >
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
            </button>
          </div>
        </div>
      </div>

      <div className="space-y-3">
        <MemoryInspector key={`${agent}-${memoryKey}`} agent={agent} />
        <SavedThreadsPanel
          agent={agent}
          onSelectThread={loadThread}
          onNewThread={() => {
            request.cancel();
            setBusy(false);
            setTurns([]);
            setThreadId(null);
            setError(null);
          }}
        />
        <div className="text-[11px] text-[#44403C] leading-relaxed">
          A joint namespace is readable by its two members and nobody else. A `/triage` turn is
          written there and to neither private side. Compare the namespace contents before and
          after the request; existing private notes remain separate.
        </div>
      </div>
    </div>
  );
}
