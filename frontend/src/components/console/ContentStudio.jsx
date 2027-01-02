import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle, Loader2, PenTool, Plus, ShieldAlert, Trash2, CheckCircle2, RefreshCw,
} from 'lucide-react';
import { apiJson, apiStream } from '../../lib/api';
import { useRequestScope } from '../../lib/useRequestScope';
import ContentDeliverableView from './ContentDeliverableView';
import DecisionReview from './DecisionReview';

const CONTENT_TYPES = [
  { id: 'blog_technical', label: 'Technical Blog' },
  { id: 'blog_promotional', label: 'Promotional Blog' },
  { id: 'email_promotional', label: 'Promotional Email' },
  { id: 'social_linkedin', label: 'LinkedIn Post' },
  { id: 'social_x_thread', label: 'X / Twitter Thread' },
];

const PIPELINE_STAGES = [
  'build_brief_pack',
  'outline_or_plan',
  'draft',
  'verify_and_critique',
  'revise',
  'governance',
];

const LENS_OPTIONS = ['branding', 'product_marketing', 'pr'];

const splitCommaList = (raw) => raw.split(',').map((s) => s.trim()).filter(Boolean);
const splitLineList = (raw) => raw.split('\n').map((s) => s.trim()).filter(Boolean);

const EMPTY_CUSTOM_PERSONA = {
  label: '',
  tone: '',
  vocabulary_register: '',
  proof_density: 'balanced',
  cta_style: '',
  anticipated_objections: '',
  forbidden_phrases: '',
};

export default function ContentStudio({ canExecute = true, canReview = true, userRole = null, onResult, onReviewUpdated }) {
  const personaRequest = useRequestScope();
  const runRequest = useRequestScope();
  const resumeRequest = useRequestScope();

  const [personasData, setPersonasData] = useState(null);
  const [personasLoading, setPersonasLoading] = useState(false);
  const [personasError, setPersonasError] = useState(null);
  const [personasVersion, setPersonasVersion] = useState(0);

  const [goal, setGoal] = useState('');
  const [contentType, setContentType] = useState('blog_technical');
  const [audiencePersona, setAudiencePersona] = useState('enterprise_cto');
  const [customPersona, setCustomPersona] = useState(EMPTY_CUSTOM_PERSONA);
  const [qualityMode, setQualityMode] = useState('standard');
  const [hitlMode, setHitlMode] = useState('post_hoc');
  const [lenses, setLenses] = useState(['branding', 'product_marketing']);
  const [streamStages, setStreamStages] = useState(true);

  const [toneOverrides, setToneOverrides] = useState('');
  const [requiredTerms, setRequiredTerms] = useState('');
  const [bannedTerms, setBannedTerms] = useState('');
  const [maxExclamations, setMaxExclamations] = useState(0);
  const [allowEmojis, setAllowEmojis] = useState(false);
  const [standingRulesText, setStandingRulesText] = useState('');
  const [saveStandingRules, setSaveStandingRules] = useState(false);
  const [inlineBriefs, setInlineBriefs] = useState([]);

  const [running, setRunning] = useState(false);
  const [activeStages, setActiveStages] = useState([]);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);

  const [feedback, setFeedback] = useState('');
  const [maxExtraRevisions, setMaxExtraRevisions] = useState(1);
  const [resuming, setResuming] = useState(false);
  const [resumeError, setResumeError] = useState(null);

  useEffect(() => {
    const pending = personaRequest.begin();
    setPersonasLoading(true);
    setPersonasError(null);
    apiJson('/api/v1/content/personas', { signal: pending.signal })
      .then((data) => {
        if (!pending.isCurrent()) return;
        setPersonasData(data);
        const ids = Object.keys(data?.personas || {});
        if (ids.length > 0 && !ids.includes(audiencePersona) && audiencePersona !== 'custom') {
          setAudiencePersona(ids[0]);
        }
      })
      .catch((err) => {
        if (pending.isCurrent() && err.name !== 'AbortError') setPersonasError(err.message);
      })
      .finally(() => {
        if (pending.isCurrent()) setPersonasLoading(false);
      });
    return personaRequest.cancel;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [personaRequest, personasVersion]);

  const toggleLens = useCallback((lens) => {
    setLenses((prev) => (prev.includes(lens) ? prev.filter((l) => l !== lens) : [...prev, lens]));
  }, []);

  const addBriefRow = () => {
    if (inlineBriefs.length >= 6) return;
    setInlineBriefs((prev) => [...prev, { title: '', content: '', source_url: '' }]);
  };

  const updateBriefRow = (idx, field, value) => {
    setInlineBriefs((prev) => prev.map((row, i) => (i === idx ? { ...row, [field]: value } : row)));
  };

  const removeBriefRow = (idx) => {
    setInlineBriefs((prev) => prev.filter((_, i) => i !== idx));
  };

  const buildPayload = () => {
    const payload = {
      goal: goal.trim(),
      content_type: contentType,
      audience_persona: audiencePersona,
      quality_mode: qualityMode,
      hitl_mode: hitlMode,
      include_cross_agent_lenses: lenses,
    };

    if (audiencePersona === 'custom') {
      payload.custom_persona = {
        persona_id: 'custom',
        label: customPersona.label.trim(),
        tone: customPersona.tone.trim(),
        vocabulary_register: customPersona.vocabulary_register.trim(),
        proof_density: customPersona.proof_density,
        cta_style: customPersona.cta_style.trim(),
        anticipated_objections: splitCommaList(customPersona.anticipated_objections),
        forbidden_phrases: splitCommaList(customPersona.forbidden_phrases),
      };
    }

    const toneList = splitCommaList(toneOverrides);
    const reqList = splitCommaList(requiredTerms);
    const banList = splitCommaList(bannedTerms);
    if (toneList.length || reqList.length || banList.length || Number(maxExclamations) > 0 || allowEmojis) {
      payload.voice_rules = {
        tone_overrides: toneList,
        required_terms: reqList,
        banned_terms: banList,
        max_exclamation_marks: Number(maxExclamations) || 0,
        allow_emojis: allowEmojis,
      };
    }

    const rules = splitLineList(standingRulesText);
    if (rules.length) {
      payload.standing_rules = rules;
      payload.save_standing_rules = saveStandingRules;
    }

    const briefs = inlineBriefs
      .map((b) => ({
        title: b.title.trim(),
        content: b.content.trim(),
        ...(b.source_url.trim() ? { source_url: b.source_url.trim() } : {}),
      }))
      .filter((b) => b.title || b.content);
    if (briefs.length) {
      payload.inline_briefs = briefs;
    }

    return payload;
  };

  const handleGenerate = async (e) => {
    e.preventDefault();
    if (running || !canExecute) return;
    if (!goal.trim()) {
      setError('Enter a content goal before generating.');
      return;
    }
    if (audiencePersona === 'custom') {
      if (!customPersona.label.trim() || !customPersona.tone.trim() || !customPersona.vocabulary_register.trim() || !customPersona.cta_style.trim()) {
        setError('Custom persona requires label, tone, vocabulary register, and CTA style.');
        return;
      }
    }

    const pending = runRequest.begin();
    setRunning(true);
    setError(null);
    setResumeError(null);
    setActiveStages([]);
    setResult(null);

    try {
      const payload = buildPayload();
      let finalData;
      if (streamStages) {
        finalData = await apiStream(
          '/api/v1/agents/social/content/stream',
          { method: 'POST', signal: pending.signal, body: JSON.stringify(payload) },
          ({ event, data }) => {
            if (!pending.isCurrent()) return;
            if (event === 'node' && data?.node) {
              setActiveStages((prev) => (prev.includes(data.node) ? prev : [...prev, data.node]));
            }
          },
        );
      } else {
        finalData = await apiJson('/api/v1/agents/social/content', {
          method: 'POST',
          signal: pending.signal,
          body: JSON.stringify(payload),
        });
      }
      if (!pending.isCurrent() || !finalData) return;
      setResult(finalData);
      if (finalData.status === 'completed') {
        onResult?.(finalData);
      }
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') {
        setError(err.message);
      }
    } finally {
      if (pending.isCurrent()) setRunning(false);
    }
  };

  const handleResume = async (approved) => {
    if (resuming || !canReview || !result?.thread_id) return;
    const pending = resumeRequest.begin();
    setResuming(true);
    setResumeError(null);
    try {
      const updated = await apiJson(`/api/v1/content/${encodeURIComponent(result.thread_id)}/resume`, {
        method: 'POST',
        signal: pending.signal,
        body: JSON.stringify({
          approved,
          feedback: feedback.trim(),
          max_extra_revisions: Number(maxExtraRevisions),
        }),
      });
      if (!pending.isCurrent()) return;
      setResult(updated);
      setFeedback('');
      if (updated.status === 'completed') {
        onResult?.(updated);
      }
    } catch (err) {
      if (pending.isCurrent() && err.name !== 'AbortError') {
        setResumeError(err.message);
      }
    } finally {
      if (pending.isCurrent()) setResuming(false);
    }
  };

  const personasMap = personasData?.personas || {};
  const selectedPersonaProfile = audiencePersona !== 'custom' ? personasMap[audiencePersona] : null;
  const personaRules = audiencePersona !== 'custom' ? (personasData?.standing_rules_by_persona?.[audiencePersona] || []) : [];
  const globalRules = personasData?.global_standing_rules || [];

  return (
    <div className="flex-1 max-w-5xl w-full mx-auto px-6 py-8 space-y-6">
      <form onSubmit={handleGenerate} className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-6 space-y-5 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E7E2D8] pb-3">
          <div className="flex items-center gap-2">
            <PenTool className="w-4 h-4 text-[#1C1917]" />
            <h3 className="text-sm font-semibold text-[#1C1917]">Social &amp; Content Studio</h3>
          </div>
          {!canExecute && (
            <span className="text-[11px] font-mono text-[#44403C] bg-[#F2EEE7] border border-[#D4D1C7] px-2 py-0.5 rounded">
              Read-only viewer role
            </span>
          )}
        </div>

        <div className="space-y-1.5">
          <label htmlFor="studio-goal" className="block text-xs font-semibold text-[#1C1917]">
            Content Goal
          </label>
          <textarea
            id="studio-goal"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            rows={3}
            required
            placeholder="Draft a technical blog comparing verified cluster specs without inventing uptime numbers..."
            className="w-full rounded-xl border border-[#D4D1C7] bg-white px-3 py-2 text-xs text-[#1C1917] placeholder-[#78716C] focus:outline-none focus:border-[#1C1917]"
          />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="space-y-1">
            <label htmlFor="studio-content-type" className="block text-xs font-medium text-[#1C1917]">Content Type</label>
            <select
              id="studio-content-type"
              value={contentType}
              onChange={(e) => setContentType(e.target.value)}
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-2 text-xs text-[#1C1917]"
            >
              {CONTENT_TYPES.map((ct) => (
                <option key={ct.id} value={ct.id}>{ct.label}</option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="studio-persona" className="block text-xs font-medium text-[#1C1917]">Audience Persona</label>
            <select
              id="studio-persona"
              value={audiencePersona}
              onChange={(e) => setAudiencePersona(e.target.value)}
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-2 text-xs text-[#1C1917]"
            >
              {Object.values(personasMap).map((p) => (
                <option key={p.persona_id} value={p.persona_id}>{p.label}</option>
              ))}
              {Object.keys(personasMap).length === 0 && (
                <option value="enterprise_cto">Enterprise CTO / VP of Infrastructure</option>
              )}
              <option value="custom">Custom Persona…</option>
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="studio-quality" className="block text-xs font-medium text-[#1C1917]">Quality Mode</label>
            <select
              id="studio-quality"
              value={qualityMode}
              onChange={(e) => setQualityMode(e.target.value)}
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-2 text-xs text-[#1C1917]"
            >
              <option value="fast">fast</option>
              <option value="standard">standard</option>
              <option value="thorough">thorough</option>
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="studio-hitl" className="block text-xs font-medium text-[#1C1917]">Governance HITL Mode</label>
            <select
              id="studio-hitl"
              value={hitlMode}
              onChange={(e) => setHitlMode(e.target.value)}
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-2 text-xs text-[#1C1917]"
            >
              <option value="post_hoc">post_hoc</option>
              <option value="blocking">blocking (pause for review)</option>
            </select>
          </div>
        </div>

        {personasLoading && <p role="status" className="text-[11px] text-[#44403C]">Loading audience personas…</p>}
        {personasError && (
          <div role="alert" className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-xs text-red-800 flex items-center justify-between gap-2">
            <span>Personas unavailable: {personasError}</span>
            <button type="button" onClick={() => setPersonasVersion((v) => v + 1)} className="inline-flex items-center gap-1 underline">
              <RefreshCw className="w-3 h-3" /> Retry
            </button>
          </div>
        )}

        {selectedPersonaProfile && (
          <div className="p-3.5 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] space-y-1.5 text-[11px] text-[#44403C]">
            <div><strong className="text-[#1C1917]">Tone:</strong> {selectedPersonaProfile.tone}</div>
            <div>
              <strong className="text-[#1C1917]">Proof density:</strong> {selectedPersonaProfile.proof_density}
              {(selectedPersonaProfile.forbidden_phrases || []).length > 0 && (
                <> · <strong className="text-[#1C1917]">Forbidden:</strong> {selectedPersonaProfile.forbidden_phrases.join(', ')}</>
              )}
            </div>
            {(personaRules.length > 0 || globalRules.length > 0) && (
              <div>
                <strong className="text-[#1C1917]">Recalled standing rules:</strong>{' '}
                {[...personaRules, ...globalRules].map((r) => r.content).join(' | ')}
              </div>
            )}
          </div>
        )}

        {audiencePersona === 'custom' && (
          <div className="p-4 rounded-xl bg-[#F7F5F0] border border-[#D4D1C7] grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            <div className="space-y-1">
              <label htmlFor="custom-persona-label" className="block font-medium text-[#1C1917]">Custom Label</label>
              <input id="custom-persona-label" value={customPersona.label} onChange={(e) => setCustomPersona({ ...customPersona, label: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" required />
            </div>
            <div className="space-y-1">
              <label htmlFor="custom-persona-proof" className="block font-medium text-[#1C1917]">Proof Density</label>
              <select id="custom-persona-proof" value={customPersona.proof_density} onChange={(e) => setCustomPersona({ ...customPersona, proof_density: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]">
                <option value="high_empirical">high_empirical</option>
                <option value="balanced">balanced</option>
                <option value="narrative_led">narrative_led</option>
              </select>
            </div>
            <div className="space-y-1">
              <label htmlFor="custom-persona-tone" className="block font-medium text-[#1C1917]">Tone</label>
              <input id="custom-persona-tone" value={customPersona.tone} onChange={(e) => setCustomPersona({ ...customPersona, tone: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" required />
            </div>
            <div className="space-y-1">
              <label htmlFor="custom-persona-vocab" className="block font-medium text-[#1C1917]">Vocabulary Register</label>
              <input id="custom-persona-vocab" value={customPersona.vocabulary_register} onChange={(e) => setCustomPersona({ ...customPersona, vocabulary_register: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" required />
            </div>
            <div className="space-y-1 md:col-span-2">
              <label htmlFor="custom-persona-cta" className="block font-medium text-[#1C1917]">CTA Style</label>
              <input id="custom-persona-cta" value={customPersona.cta_style} onChange={(e) => setCustomPersona({ ...customPersona, cta_style: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" required />
            </div>
            <div className="space-y-1">
              <label htmlFor="custom-persona-objections" className="block font-medium text-[#1C1917]">Anticipated Objections (comma-separated)</label>
              <input id="custom-persona-objections" value={customPersona.anticipated_objections} onChange={(e) => setCustomPersona({ ...customPersona, anticipated_objections: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" />
            </div>
            <div className="space-y-1">
              <label htmlFor="custom-persona-forbidden" className="block font-medium text-[#1C1917]">Forbidden Phrases (comma-separated)</label>
              <input id="custom-persona-forbidden" value={customPersona.forbidden_phrases} onChange={(e) => setCustomPersona({ ...customPersona, forbidden_phrases: e.target.value })}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs text-[#1C1917]" />
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-4 text-xs text-[#1C1917]">
          <span className="font-medium">Cross-agent lenses:</span>
          {LENS_OPTIONS.map((lens) => (
            <label key={lens} className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={lenses.includes(lens)}
                onChange={() => toggleLens(lens)}
              />
              <span>{lens.replace('_', ' ')}</span>
            </label>
          ))}
        </div>

        <details className="rounded-xl border border-[#E0DACE] bg-[#FDFBF7] p-3.5 text-xs space-y-3">
          <summary className="cursor-pointer font-semibold text-[#1C1917]">
            Advanced: Voice Rules, Standing Rules &amp; Inline Briefs
          </summary>

          <div className="pt-3 grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="space-y-1">
              <label htmlFor="studio-tone-overrides" className="block font-medium text-[#1C1917]">Tone overrides (comma)</label>
              <input id="studio-tone-overrides" value={toneOverrides} onChange={(e) => setToneOverrides(e.target.value)}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs" />
            </div>
            <div className="space-y-1">
              <label htmlFor="studio-required-terms" className="block font-medium text-[#1C1917]">Required terms (comma)</label>
              <input id="studio-required-terms" value={requiredTerms} onChange={(e) => setRequiredTerms(e.target.value)}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs" />
            </div>
            <div className="space-y-1">
              <label htmlFor="studio-banned-terms" className="block font-medium text-[#1C1917]">Banned terms (comma)</label>
              <input id="studio-banned-terms" value={bannedTerms} onChange={(e) => setBannedTerms(e.target.value)}
                className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs" />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-4 pt-2">
            <label className="inline-flex items-center gap-2">
              <span className="font-medium text-[#1C1917]">Max exclamation marks</span>
              <input
                type="number"
                min={0}
                max={3}
                value={maxExclamations}
                onChange={(e) => setMaxExclamations(Number(e.target.value))}
                className="w-16 rounded-lg border border-[#D4D1C7] bg-white px-2 py-1 text-xs"
              />
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={allowEmojis} onChange={(e) => setAllowEmojis(e.target.checked)} />
              <span>Allow emojis</span>
            </label>
          </div>

          <div className="space-y-1.5 pt-2 border-t border-[#E7E2D8]">
            <label htmlFor="studio-standing-rules" className="block font-medium text-[#1C1917]">Standing rules (one per line)</label>
            <textarea
              id="studio-standing-rules"
              rows={2}
              value={standingRulesText}
              onChange={(e) => setStandingRulesText(e.target.value)}
              className="w-full rounded-lg border border-[#D4D1C7] bg-white px-2.5 py-1.5 text-xs"
            />
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={saveStandingRules} onChange={(e) => setSaveStandingRules(e.target.checked)} />
              <span>Save standing rules to social memory</span>
            </label>
          </div>

          <div className="space-y-2 pt-2 border-t border-[#E7E2D8]">
            <div className="flex items-center justify-between">
              <span className="font-medium text-[#1C1917]">Inline first-party briefs ({inlineBriefs.length}/6)</span>
              <button
                type="button"
                onClick={addBriefRow}
                disabled={inlineBriefs.length >= 6}
                className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[#D4D1C7] bg-white text-[11px] disabled:opacity-50"
              >
                <Plus className="w-3 h-3" /> Add brief
              </button>
            </div>
            {inlineBriefs.map((row, idx) => (
              <div key={idx} className="p-2.5 rounded-lg bg-white border border-[#E0DACE] space-y-2">
                <div className="flex items-center gap-2">
                  <input
                    aria-label={`Brief ${idx + 1} title`}
                    placeholder="Fact title"
                    value={row.title}
                    onChange={(e) => updateBriefRow(idx, 'title', e.target.value)}
                    className="flex-1 rounded border border-[#D4D1C7] px-2 py-1 text-xs"
                  />
                  <input
                    aria-label={`Brief ${idx + 1} source URL`}
                    placeholder="https://source (optional)"
                    value={row.source_url}
                    onChange={(e) => updateBriefRow(idx, 'source_url', e.target.value)}
                    className="flex-1 rounded border border-[#D4D1C7] px-2 py-1 text-xs"
                  />
                  <button type="button" aria-label={`Remove brief ${idx + 1}`} onClick={() => removeBriefRow(idx)} className="p-1 text-[#44403C] hover:text-red-700">
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
                <textarea
                  aria-label={`Brief ${idx + 1} content`}
                  placeholder="First-party fact (at least 10 characters)"
                  rows={2}
                  value={row.content}
                  onChange={(e) => updateBriefRow(idx, 'content', e.target.value)}
                  className="w-full rounded border border-[#D4D1C7] px-2 py-1 text-xs"
                />
              </div>
            ))}
          </div>
        </details>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <label className="inline-flex items-center gap-2 text-xs text-[#1C1917] cursor-pointer">
            <input type="checkbox" checked={streamStages} onChange={(e) => setStreamStages(e.target.checked)} />
            <span>Stream live stages</span>
          </label>
          <button
            type="submit"
            disabled={running || !canExecute}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#1C1917] hover:bg-[#44403C] text-white text-xs font-semibold disabled:opacity-50 transition-colors"
          >
            {running ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PenTool className="w-3.5 h-3.5" />}
            <span>{running ? 'Generating…' : 'Generate Content'}</span>
          </button>
        </div>
      </form>

      {(running || activeStages.length > 0) && (
        <div role="status" className="p-4 rounded-xl bg-white border border-[#E7E2D8] space-y-2">
          <div className="text-[10px] font-mono uppercase tracking-wider text-[#44403C]">
            Pipeline progress {running ? '(running)' : '(finished)'}
          </div>
          <div className="flex flex-wrap gap-2">
            {PIPELINE_STAGES.map((stage) => {
              const seen = activeStages.includes(stage);
              return (
                <span
                  key={stage}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-mono border ${
                    seen
                      ? 'bg-emerald-50 text-emerald-800 border-emerald-200 font-semibold'
                      : 'bg-[#F7F5F0] text-[#44403C] border-[#E0DACE]'
                  }`}
                >
                  {seen && <CheckCircle2 className="w-3 h-3" />}
                  {stage}
                </span>
              );
            })}
          </div>
        </div>
      )}

      {error && (
        <div role="alert" className="p-3.5 rounded-xl bg-red-50 border border-red-200 text-xs text-red-800 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {result && result.status === 'interrupted' && (
        <section aria-label="Human review required" className="p-5 rounded-2xl bg-amber-50 border border-amber-300 space-y-3 text-xs text-amber-950">
          <div className="flex items-center gap-2 font-semibold text-sm">
            <ShieldAlert className="w-4 h-4 text-amber-800" />
            <span>Paused for Human Review (thread {result.thread_id})</span>
          </div>
          <p>{result.escalation_reason || result.interrupt_payload?.reason || 'Escalated content requires reviewer approval or revision before finalization.'}</p>

          {resumeError && (
            <div role="alert" className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800">
              {resumeError}
            </div>
          )}

          {!canReview && (
            <p className="text-[11px] font-medium text-amber-900">
              Only cmo_reviewer or admin roles can approve or request revisions on escalated content.
            </p>
          )}

          <div className="grid grid-cols-1 md:grid-cols-[1fr_140px] gap-3">
            <div className="space-y-1">
              <label htmlFor="studio-resume-feedback" className="block font-medium">Reviewer feedback</label>
              <textarea
                id="studio-resume-feedback"
                rows={2}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                disabled={resuming || !canReview}
                className="w-full rounded-lg border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-[#1C1917]"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="studio-max-revisions" className="block font-medium">Max extra revisions</label>
              <select
                id="studio-max-revisions"
                value={maxExtraRevisions}
                onChange={(e) => setMaxExtraRevisions(Number(e.target.value))}
                disabled={resuming || !canReview}
                className="w-full rounded-lg border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-[#1C1917]"
              >
                <option value={0}>0</option>
                <option value={1}>1</option>
                <option value={2}>2</option>
              </select>
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => handleResume(true)}
              disabled={resuming || !canReview}
              className="px-3.5 py-2 rounded-lg bg-[#1C1917] text-white font-semibold disabled:opacity-50"
            >
              Approve &amp; finalize
            </button>
            <button
              type="button"
              onClick={() => handleResume(false)}
              disabled={resuming || !canReview}
              className="px-3.5 py-2 rounded-lg bg-white border border-[#1C1917] text-[#1C1917] font-semibold disabled:opacity-50"
            >
              Request revision
            </button>
          </div>
        </section>
      )}

      {result && (
        <div className="space-y-4">
          <ContentDeliverableView data={result} />
          {result.status === 'completed' && result.decision_id && (
            <DecisionReview decisionId={result.decision_id} userRole={userRole} onUpdated={onReviewUpdated} />
          )}
        </div>
      )}
    </div>
  );
}
