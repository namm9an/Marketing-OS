import React, { useState } from 'react';
import {
  Check, Copy, ShieldAlert, ShieldCheck, AlertTriangle, Layers, FileCode2, Mail, MessageSquareText,
} from 'lucide-react';
import { safeHttpUrl } from '../../lib/presentation';
import ExecutionDetails from '../ExecutionDetails';

const CONTENT_TYPE_LABELS = {
  blog_technical: 'Technical Blog',
  blog_promotional: 'Promotional Blog',
  email_promotional: 'Promotional Email',
  social_linkedin: 'LinkedIn Post',
  social_x_thread: 'X / Twitter Thread',
};

function deliverableToMarkdown(data) {
  const d = data?.deliverable;
  if (!d) return '';
  if (d.content_type === 'blog_technical') {
    return `# ${d.title}\n\n${d.summary}\n\n${d.body_markdown}\n\n\`\`\`\n${d.architecture_or_code_block}\n\`\`\`\n\n**CTA:** ${d.cta}\n`;
  }
  if (d.content_type === 'blog_promotional') {
    const pillars = (d.value_pillars || []).map((p) => `- ${p}`).join('\n');
    return `# ${d.title}\n\n${d.summary}\n\n## Value Pillars\n${pillars}\n\n${d.body_markdown}\n\n**CTA:** ${d.cta}\n`;
  }
  if (d.content_type === 'email_promotional') {
    return `**Subject:** ${d.subject_line}\n**Preheader:** ${d.preheader}\n\n${d.greeting}\n\n${d.body_markdown}\n\n**CTA:** ${d.cta_label} (${d.cta_url})\n\n---\n${d.unsubscribe_footer}\n`;
  }
  if (d.content_type === 'social_linkedin') {
    const tags = (d.hashtags || []).join(' ');
    return `${d.hook_before_fold}\n\n${d.full_post}\n\n${tags ? `${tags}\n\n` : ''}${d.cta}\n`;
  }
  if (d.content_type === 'social_x_thread') {
    const posts = (d.posts || []).map((p, i) => `${i + 1}/${d.posts.length} ${p}`).join('\n\n');
    return `**${d.topic_hook}**\n\n${posts}\n\n${d.cta}\n`;
  }
  return '';
}

function DeliverableBody({ deliverable }) {
  if (!deliverable) {
    return <p className="text-xs text-[#44403C]">No deliverable payload returned for this run.</p>;
  }

  if (deliverable.content_type === 'blog_technical') {
    return (
      <div className="space-y-4">
        <div className="space-y-1">
          <div className="flex items-center gap-1.5 text-[10px] font-mono uppercase tracking-wider text-[#44403C]">
            <FileCode2 className="w-3.5 h-3.5" /> /{deliverable.slug}
          </div>
          <h4 className="text-base font-bold text-[#1C1917] leading-snug">{deliverable.title}</h4>
          <p className="text-xs text-[#44403C] leading-relaxed">{deliverable.summary}</p>
        </div>
        <div className="p-4 rounded-xl bg-[#FDFBF7] border border-[#E7E2D8] text-xs text-[#1C1917] leading-relaxed whitespace-pre-wrap">
          {deliverable.body_markdown}
        </div>
        {deliverable.architecture_or_code_block && (
          <div className="space-y-1">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Architecture / Code Block</div>
            <pre className="p-4 rounded-xl bg-[#1C1917] text-[#FBF9F5] text-[11px] font-mono overflow-x-auto leading-relaxed">
              <code>{deliverable.architecture_or_code_block}</code>
            </pre>
          </div>
        )}
        <div className="p-3 rounded-xl bg-[#F7F5F0] border-l-4 border-[#D97757] text-xs text-[#1C1917]">
          <span className="font-semibold">CTA: </span>{deliverable.cta}
        </div>
      </div>
    );
  }

  if (deliverable.content_type === 'blog_promotional') {
    return (
      <div className="space-y-4">
        <div className="space-y-1">
          <div className="text-[10px] font-mono uppercase tracking-wider text-[#44403C]">/{deliverable.slug}</div>
          <h4 className="text-base font-bold text-[#1C1917] leading-snug">{deliverable.title}</h4>
          <p className="text-xs text-[#44403C] leading-relaxed">{deliverable.summary}</p>
        </div>
        {Array.isArray(deliverable.value_pillars) && deliverable.value_pillars.length > 0 && (
          <div className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Value Pillars</div>
            <ul className="grid grid-cols-1 md:grid-cols-2 gap-2">
              {deliverable.value_pillars.map((pillar, i) => (
                <li key={i} className="p-3 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] text-xs text-[#1C1917]">
                  {pillar}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="p-4 rounded-xl bg-[#FDFBF7] border border-[#E7E2D8] text-xs text-[#1C1917] leading-relaxed whitespace-pre-wrap">
          {deliverable.body_markdown}
        </div>
        <div className="p-3 rounded-xl bg-[#F7F5F0] border-l-4 border-[#D97757] text-xs text-[#1C1917]">
          <span className="font-semibold">CTA: </span>{deliverable.cta}
        </div>
      </div>
    );
  }

  if (deliverable.content_type === 'email_promotional') {
    const ctaHref = safeHttpUrl(deliverable.cta_url);
    return (
      <div className="rounded-xl border border-[#D4D1C7] bg-[#FDFBF7] overflow-hidden">
        <div className="px-4 py-3 bg-[#F2EEE7] border-b border-[#E0DACE] space-y-1 text-xs">
          <div className="flex items-center gap-1.5 font-semibold text-[#1C1917]">
            <Mail className="w-3.5 h-3.5 shrink-0" />
            <span>{deliverable.subject_line}</span>
          </div>
          <div className="text-[11px] text-[#44403C]">Preheader: {deliverable.preheader}</div>
        </div>
        <div className="p-4 space-y-3 text-xs text-[#1C1917]">
          <p className="font-medium">{deliverable.greeting}</p>
          <div className="leading-relaxed whitespace-pre-wrap">{deliverable.body_markdown}</div>
          <div className="pt-1">
            {ctaHref ? (
              <a
                href={ctaHref}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center px-4 py-2 rounded-lg bg-[#1C1917] text-white font-medium text-xs hover:bg-[#44403C] transition-colors"
              >
                {deliverable.cta_label}
              </a>
            ) : (
              <span className="inline-flex items-center px-3 py-1.5 rounded-lg bg-[#F2EEE7] border border-[#D4D1C7] text-[#1C1917] font-medium text-xs">
                {deliverable.cta_label} ({deliverable.cta_url})
              </span>
            )}
          </div>
          <div className="pt-3 border-t border-[#E7E2D8] text-[11px] text-[#44403C]">
            {deliverable.unsubscribe_footer}
          </div>
        </div>
      </div>
    );
  }

  if (deliverable.content_type === 'social_linkedin') {
    return (
      <div className="space-y-3">
        <div className="p-3.5 rounded-xl bg-[#FDFBF7] border-l-4 border-[#D97757] border border-[#E7E2D8] space-y-1">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">Hook Before Fold</div>
          <p className="text-xs font-semibold text-[#1C1917] leading-relaxed">{deliverable.hook_before_fold}</p>
        </div>
        <div className="p-4 rounded-xl bg-white border border-[#E7E2D8] text-xs text-[#1C1917] leading-relaxed whitespace-pre-wrap">
          {deliverable.full_post}
        </div>
        {Array.isArray(deliverable.hashtags) && deliverable.hashtags.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {deliverable.hashtags.map((tag, i) => (
              <span key={i} className="px-2 py-0.5 rounded-md bg-[#F2EEE7] border border-[#E0DACE] text-[10px] font-mono text-[#44403C]">
                {tag.startsWith('#') ? tag : `#${tag}`}
              </span>
            ))}
          </div>
        )}
        <div className="text-xs text-[#1C1917]">
          <span className="font-semibold">CTA: </span>{deliverable.cta}
        </div>
      </div>
    );
  }

  if (deliverable.content_type === 'social_x_thread') {
    const posts = Array.isArray(deliverable.posts) ? deliverable.posts : [];
    return (
      <div className="space-y-3">
        <div className="p-3.5 rounded-xl bg-[#FDFBF7] border border-[#E7E2D8] space-y-1">
          <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#44403C]">
            <MessageSquareText className="w-3.5 h-3.5" /> Topic Hook
          </div>
          <p className="text-xs font-semibold text-[#1C1917]">{deliverable.topic_hook}</p>
        </div>
        <ol className="space-y-2">
          {posts.map((post, i) => (
            <li key={i} className="p-3.5 rounded-xl bg-white border border-[#E7E2D8] space-y-1.5">
              <div className="flex items-center justify-between text-[10px] font-mono text-[#44403C]">
                <span>{i + 1}/{posts.length}</span>
                <span>{String(post).length} chars</span>
              </div>
              <p className="text-xs text-[#1C1917] leading-relaxed whitespace-pre-wrap">{post}</p>
            </li>
          ))}
        </ol>
        <div className="text-xs text-[#1C1917]">
          <span className="font-semibold">CTA: </span>{deliverable.cta}
        </div>
      </div>
    );
  }

  return (
    <pre className="p-3 rounded-xl bg-[#F7F5F0] border border-[#E0DACE] text-[11px] font-mono overflow-x-auto">
      {JSON.stringify(deliverable, null, 2)}
    </pre>
  );
}

export default function ContentDeliverableView({ data }) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(null);

  if (!data) return null;

  const verification = data.verification;
  const layerA = verification?.layer_a;
  const layerB = verification?.layer_b;
  const briefPack = data.brief_pack;
  const outline = data.outline;
  const revisions = Array.isArray(data.revisions) ? data.revisions : [];
  const evidenceIds = Array.isArray(data.evidence_ids) ? data.evidence_ids : [];
  const recalledRuleIds = Array.isArray(data.recalled_rule_ids) ? data.recalled_rule_ids : [];
  const contentType = data.content_type || data.deliverable?.content_type;

  const handleCopy = async () => {
    setCopyError(null);
    const md = deliverableToMarkdown(data);
    if (!md) return;
    try {
      await navigator.clipboard.writeText(md);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopyError('Could not copy to clipboard.');
    }
  };

  return (
    <div className="bg-white/95 border border-[#E7E2D8] rounded-2xl p-5 space-y-5 shadow-xs">
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 pb-3 border-b border-[#E7E2D8]">
        <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono uppercase">
          {contentType && (
            <span className="px-2 py-0.5 rounded-md bg-[#1C1917] text-white font-semibold">
              {CONTENT_TYPE_LABELS[contentType] || contentType}
            </span>
          )}
          {data.audience_persona && (
            <span className="px-2 py-0.5 rounded-md bg-[#F2EEE7] text-[#1C1917] border border-[#E0DACE]">
              {data.audience_persona}
            </span>
          )}
          {data.quality_mode && (
            <span className="px-2 py-0.5 rounded-md bg-[#F2EEE7] text-[#44403C] border border-[#E0DACE]">
              quality: {data.quality_mode}
            </span>
          )}
          {data.hitl_mode && (
            <span className="px-2 py-0.5 rounded-md bg-[#F2EEE7] text-[#44403C] border border-[#E0DACE]">
              hitl: {data.hitl_mode}
            </span>
          )}
          {data.status && (
            <span className={`px-2 py-0.5 rounded-md font-semibold border ${
              data.status === 'interrupted'
                ? 'bg-amber-50 text-amber-900 border-amber-300'
                : 'bg-emerald-50 text-emerald-800 border-emerald-200'
            }`}>
              {data.status}
            </span>
          )}
          {data.confidence && (
            <span className="px-2 py-0.5 rounded-md bg-[#F7F5F0] text-[#44403C] border border-[#E0DACE]">
              confidence: {data.confidence}
            </span>
          )}
          {data.escalated && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-red-50 text-red-800 border border-red-200 font-semibold">
              <ShieldAlert className="w-3 h-3" /> Escalated
            </span>
          )}
        </div>

        {data.deliverable && (
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[#D4D1C7] bg-white hover:bg-[#F2EEE7] text-xs font-medium text-[#1C1917] shrink-0 transition-colors"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-emerald-700" /> : <Copy className="w-3.5 h-3.5" />}
            <span>{copied ? 'Copied!' : 'Copy Markdown'}</span>
          </button>
        )}
      </div>

      {copyError && <p role="alert" className="text-xs text-red-700">{copyError}</p>}

      {data.notice && (
        <div role="status" className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{data.notice}</span>
        </div>
      )}

      {data.escalated && data.escalation_reason && (
        <div className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs text-red-900">
          <strong>Escalation reason:</strong> {data.escalation_reason}
        </div>
      )}

      <DeliverableBody deliverable={data.deliverable} />

      {verification && (
        <section aria-label="Two-layer verification" className="rounded-xl border border-[#E0DACE] bg-[#F7F5F0]/80 p-4 space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-[#1C1917]">
              {verification.overall_passed
                ? <ShieldCheck className="w-4 h-4 text-emerald-700" />
                : <ShieldAlert className="w-4 h-4 text-amber-700" />}
              <span>Two-Layer Verification: {verification.overall_passed ? 'Passed' : 'Needs Review'}</span>
            </div>
            {revisions.length > 0 && (
              <span className="font-mono text-[10px] text-[#44403C]">
                {revisions.length} revision{revisions.length === 1 ? '' : 's'}
              </span>
            )}
          </div>

          {layerA && (
            <div className="p-3 rounded-lg bg-white border border-[#E7E2D8] space-y-1.5">
              <div className="font-semibold text-[#1C1917]">
                Layer A (Deterministic checks): {layerA.passed ? 'Passed' : 'Failed'}
              </div>
              {layerA.citation_check && Object.keys(layerA.citation_check).length > 0 && (
                <div className="text-[11px] text-[#44403C]">
                  Citations: {layerA.citation_check.valid_count ?? layerA.citation_check.valid ?? '—'} valid
                  {layerA.citation_check.invalid_count != null ? `, ${layerA.citation_check.invalid_count} invalid` : ''}
                </div>
              )}
              {layerA.grounding_check && Object.keys(layerA.grounding_check).length > 0 && (
                <div className="text-[11px] text-[#44403C]">
                  Grounding: {typeof layerA.grounding_check.verified === 'boolean'
                    ? (layerA.grounding_check.verified ? 'Verified' : 'Flagged')
                    : (layerA.grounding_check.status || 'Checked')}
                </div>
              )}
              {(layerA.channel_violations || []).length > 0 && (
                <ul className="list-disc pl-5 text-[11px] text-red-800 space-y-0.5">
                  {layerA.channel_violations.map((v, i) => <li key={i}>Channel: {v}</li>)}
                </ul>
              )}
              {(layerA.embargo_or_voice_violations || []).length > 0 && (
                <ul className="list-disc pl-5 text-[11px] text-red-800 space-y-0.5">
                  {layerA.embargo_or_voice_violations.map((v, i) => <li key={i}>Voice/Embargo: {v}</li>)}
                </ul>
              )}
            </div>
          )}

          {layerB && (
            <div className="p-3 rounded-lg bg-white border border-[#E7E2D8] space-y-2">
              <div className="font-semibold text-[#1C1917]">
                Layer B (Critique rubric): {layerB.approved ? 'Approved' : 'Revision requested'}
              </div>
              <dl className="grid grid-cols-2 sm:grid-cols-5 gap-2 text-[11px]">
                {[
                  ['Factual', layerB.factual_grounding],
                  ['Audience', layerB.audience_fit],
                  ['Format', layerB.format_fit],
                  ['Voice', layerB.voice_compliance],
                  ['Claim safety', layerB.claim_safety],
                ].map(([label, score]) => (
                  <div key={label} className="p-2 rounded bg-[#F7F5F0] border border-[#E0DACE] text-center">
                    <dt className="text-[10px] text-[#44403C]">{label}</dt>
                    <dd className="font-mono font-semibold text-[#1C1917]">{score}/5</dd>
                  </div>
                ))}
              </dl>
              <p className="text-[11px] text-[#44403C] leading-relaxed">{layerB.reasoning}</p>
              {(layerB.revision_instructions || []).length > 0 && (
                <ul className="list-disc pl-5 text-[11px] text-[#1C1917] space-y-0.5">
                  {layerB.revision_instructions.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              )}
            </div>
          )}

          {(verification.issues || []).length > 0 && (
            <ul className="list-disc pl-5 text-[11px] text-amber-900 space-y-0.5">
              {verification.issues.map((issue, i) => <li key={i}>{issue}</li>)}
            </ul>
          )}

          {revisions.length > 0 && (
            <details className="text-[11px] text-[#44403C]">
              <summary className="cursor-pointer font-medium text-[#1C1917]">Revision trail ({revisions.length})</summary>
              <ol className="mt-1.5 space-y-1 list-decimal pl-5">
                {revisions.map((rev, i) => (
                  <li key={i}>
                    Iteration {rev.iteration} ({rev.triggered_by}): {(rev.issues || []).join('; ') || 'Refined'}
                  </li>
                ))}
              </ol>
            </details>
          )}
        </section>
      )}

      {(outline || briefPack || evidenceIds.length > 0 || recalledRuleIds.length > 0) && (
        <details className="rounded-xl border border-[#E0DACE] bg-[#FDFBF7] p-3.5 text-xs">
          <summary className="cursor-pointer font-semibold text-[#1C1917] flex items-center gap-1.5">
            <Layers className="w-3.5 h-3.5" /> Outline &amp; Brief Pack
          </summary>
          <div className="mt-3 space-y-3 text-[11px] text-[#44403C]">
            {outline && (
              <div className="space-y-1.5">
                <div className="font-semibold text-[#1C1917]">Outline</div>
                <p><strong>Hook thesis:</strong> {outline.hook_thesis}</p>
                <p><strong>Target words:</strong> {outline.target_word_count} · <strong>CTA:</strong> {outline.cta_strategy}</p>
                <ol className="list-decimal pl-5 space-y-1">
                  {(outline.sections || []).map((s, i) => (
                    <li key={i}>
                      <strong>{s.heading}:</strong> {s.key_point}
                      {(s.evidence_ids || []).length > 0 && (
                        <span className="font-mono text-[10px]"> [{s.evidence_ids.join(', ')}]</span>
                      )}
                    </li>
                  ))}
                </ol>
              </div>
            )}

            {briefPack && (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-[#1C1917]">Brief Pack</span>
                  <span className="px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 text-[10px] font-mono">
                    Private specialist memories isolated
                  </span>
                </div>
                {(briefPack.specialist_lenses || []).length > 0 ? (
                  <div className="space-y-1">
                    {briefPack.specialist_lenses.map((lens, i) => (
                      <div key={i} className="p-2 rounded bg-white border border-[#E7E2D8]">
                        <span className="font-mono text-[10px] uppercase font-semibold text-[#1C1917]">{lens.agent_type}</span>: {lens.angle}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p>No cross-agent lenses requested.</p>
                )}
              </div>
            )}

            {evidenceIds.length > 0 && (
              <div>
                <strong className="text-[#1C1917]">Cited evidence IDs:</strong>{' '}
                <span className="font-mono break-all">{evidenceIds.join(', ')}</span>
              </div>
            )}
            {recalledRuleIds.length > 0 && (
              <div>
                <strong className="text-[#1C1917]">Recalled standing rule IDs:</strong>{' '}
                <span className="font-mono break-all">{recalledRuleIds.join(', ')}</span>
              </div>
            )}
          </div>
        </details>
      )}

      <ExecutionDetails metrics={data.telemetry || data.metrics} />
    </div>
  );
}
