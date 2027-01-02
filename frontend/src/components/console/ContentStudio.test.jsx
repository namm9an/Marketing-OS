import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ContentStudio from './ContentStudio';

const PERSONAS_FIXTURE = {
  success: true,
  personas: {
    enterprise_cto: {
      persona_id: 'enterprise_cto',
      label: 'Enterprise CTO / VP of Infrastructure',
      tone: 'Architectural and quantified',
      proof_density: 'high_empirical',
      forbidden_phrases: ['game-changer'],
    },
  },
  standing_rules_by_persona: {
    enterprise_cto: [{ id: 'rule-1', content: 'Always cite SLA sources' }],
  },
  global_standing_rules: [],
};

const makeSseStream = (events) => {
  const encoder = new TextEncoder();
  let i = 0;
  return {
    getReader: () => ({
      read: async () => {
        if (i >= events.length) return { done: true, value: undefined };
        const { event, data } = events[i++];
        return { done: false, value: encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`) };
      },
    }),
  };
};

describe('ContentStudio', () => {
  it('loads personas, streams pipeline nodes, and renders a technical blog deliverable', async () => {
    const completedPayload = {
      success: true,
      status: 'completed',
      thread_id: 'thread-tech-1',
      decision_id: 'dec-tech-1',
      content_type: 'blog_technical',
      audience_persona: 'enterprise_cto',
      quality_mode: 'standard',
      hitl_mode: 'post_hoc',
      confidence: 'High',
      deliverable: {
        content_type: 'blog_technical',
        title: 'Zero-Guess Cluster Verification',
        slug: 'zero-guess-cluster-verification',
        summary: 'Grounded summary.',
        body_markdown: 'Verified architecture notes.',
        architecture_or_code_block: 'curl /readyz',
        cta: 'Schedule an architecture review',
      },
      verification: {
        overall_passed: true,
        issues: [],
        layer_a: { passed: true, citation_check: { valid_count: 2 }, grounding_check: { verified: true }, channel_violations: [], embargo_or_voice_violations: [] },
        layer_b: { reasoning: 'Strong evidence fit.', factual_grounding: 5, audience_fit: 4, format_fit: 5, voice_compliance: 5, claim_safety: 5, approved: true, revision_instructions: [] },
      },
      brief_pack: { specialist_lenses: [{ agent_type: 'branding', angle: 'Lead with trust' }], private_memory_accessed: false },
      evidence_ids: ['ev-1'],
      telemetry: { source: 'mock', model: 'mock-fallback', retrieval_ms: 8.2, cost_usd: 0 },
    };

    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (url === '/api/v1/content/personas') {
        return { ok: true, status: 200, json: async () => PERSONAS_FIXTURE };
      }
      if (url === '/api/v1/agents/social/content/stream') {
        return {
          ok: true,
          status: 200,
          headers: { get: () => 'text/event-stream' },
          body: makeSseStream([
            { event: 'node', data: { node: 'build_brief_pack' } },
            { event: 'node', data: { node: 'draft' } },
            { event: 'completed', data: completedPayload },
          ]),
        };
      }
      return { ok: true, status: 200, json: async () => ({ decision: { id: 'dec-tech-1', review_status: 'unreviewed', reviews: [] } }) };
    }));

    const onResult = vi.fn();
    render(<ContentStudio canExecute canReview userRole="admin" onResult={onResult} />);
    expect(await screen.findByText(/Always cite SLA sources/)).toBeVisible();

    fireEvent.change(screen.getByLabelText('Content Goal'), { target: { value: 'Explain our grounding checks' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Content' }));

    expect(await screen.findByText('Zero-Guess Cluster Verification')).toBeVisible();
    expect(screen.getByText('curl /readyz')).toBeVisible();
    expect(screen.getByText(/Two-Layer Verification: Passed/)).toBeVisible();
    expect(onResult).toHaveBeenCalledWith(completedPayload);
  });

  it('handles blocking HITL interrupt, surfaces maker-checker 409, and completes resume', async () => {
    const interruptedPayload = {
      success: true,
      status: 'interrupted',
      thread_id: 'thread-hitl-1',
      content_type: 'email_promotional',
      audience_persona: 'enterprise_cto',
      quality_mode: 'standard',
      hitl_mode: 'blocking',
      escalated: true,
      escalation_reason: 'Regulatory claim requires human sign-off',
      deliverable: {
        content_type: 'email_promotional',
        subject_line: 'Verified Cloud Brief',
        preheader: 'No invented SLAs',
        greeting: 'Hello team,',
        body_markdown: 'Body copy.',
        cta_label: 'Read Packet',
        cta_url: 'https://example.com/packet',
        unsubscribe_footer: 'Unsubscribe here.',
      },
    };
    const resumedPayload = { ...interruptedPayload, status: 'completed', decision_id: 'dec-hitl-1', escalated: false };
    let resumeAttempts = 0;

    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (url === '/api/v1/content/personas') {
        return { ok: true, status: 200, json: async () => PERSONAS_FIXTURE };
      }
      if (url === '/api/v1/agents/social/content') {
        return { ok: true, status: 200, json: async () => interruptedPayload };
      }
      if (url === '/api/v1/content/thread-hitl-1/resume') {
        resumeAttempts += 1;
        if (resumeAttempts === 1) {
          return {
            ok: false,
            status: 409,
            json: async () => ({ error: 'maker_checker_violation', message: 'Creators cannot review their own escalated content.' }),
          };
        }
        return { ok: true, status: 200, json: async () => resumedPayload };
      }
      return { ok: true, status: 200, json: async () => ({ decision: { id: 'dec-hitl-1', review_status: 'approved', reviews: [] } }) };
    }));

    render(<ContentStudio canExecute canReview userRole="cmo_reviewer" />);
    fireEvent.click(screen.getByLabelText('Stream live stages'));
    fireEvent.change(screen.getByLabelText('Content Goal'), { target: { value: 'Send compliance update email' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Content' }));

    expect(await screen.findByText(/Paused for Human Review/)).toBeVisible();
    expect(screen.getByText('Verified Cloud Brief')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Approve & finalize' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Creators cannot review their own escalated content/);

    fireEvent.click(screen.getByRole('button', { name: 'Approve & finalize' }));
    await waitFor(() => expect(screen.queryByText(/Paused for Human Review/)).not.toBeInTheDocument());
  });

  it('supports custom persona input fields and submits custom_persona payload', async () => {
    const fetchMock = vi.fn(async (url) => {
      if (url === '/api/v1/content/personas') {
        return { ok: true, status: 200, json: async () => PERSONAS_FIXTURE };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          status: 'completed',
          thread_id: 't-c',
          content_type: 'social_linkedin',
          audience_persona: 'custom',
          deliverable: {
            content_type: 'social_linkedin',
            hook_before_fold: 'Hook line',
            full_post: 'Full post copy.',
            hashtags: ['#infra'],
            cta: 'Comment below',
          },
        }),
      };
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ContentStudio canExecute canReview />);
    fireEvent.click(screen.getByLabelText('Stream live stages'));
    fireEvent.change(screen.getByLabelText('Audience Persona'), { target: { value: 'custom' } });
    fireEvent.change(screen.getByLabelText('Custom Label'), { target: { value: 'FinOps Lead' } });
    fireEvent.change(screen.getByLabelText('Tone'), { target: { value: 'Analytical' } });
    fireEvent.change(screen.getByLabelText('Vocabulary Register'), { target: { value: 'unit economics' } });
    fireEvent.change(screen.getByLabelText('CTA Style'), { target: { value: 'Request cost breakdown' } });
    fireEvent.change(screen.getByLabelText('Content Goal'), { target: { value: 'Explain predictable GPU pricing' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate Content' }));

    expect(await screen.findByText('Hook line')).toBeVisible();
    const [, opts] = fetchMock.mock.calls.find(([url]) => url === '/api/v1/agents/social/content');
    expect(JSON.parse(opts.body).custom_persona).toMatchObject({
      persona_id: 'custom',
      label: 'FinOps Lead',
      tone: 'Analytical',
      vocabulary_register: 'unit economics',
      cta_style: 'Request cost breakdown',
    });
  });
});
