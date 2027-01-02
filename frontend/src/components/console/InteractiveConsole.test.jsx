import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import InteractiveConsole from './InteractiveConsole';

vi.mock('../ShaderCanvas', () => ({ default: () => null }));

const result = {
  success: true, goalStatement: 'Original goal',
  positioning: { statement: 'The complete original positioning statement.', state: 'ACTIVE' },
  decision: { id: 'run-1', selected_option: 'Saved strategy title', confidence: 'Medium',
    rationale: 'Original reasoning', risks: 'Original risks', reasoning_source: 'langgraph:branding:mock-fallback' },
  knowledge_units: [{ content: 'Original generated summary', class: 'fact', confidence: 'medium' }],
};

function installApi(rows) {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    const data = url === '/api/me' ? { authenticated: true, username: 'operator' }
      : url === '/api/history' ? { success: true, history: rows } : {};
    return { ok: true, status: 200, json: async () => data };
  }));
}

describe('persistent result history', () => {
  it('selects the recorded specialist when reopening its result', async () => {
    const recorded = { ...result, decision: { ...result.decision, reasoning_source: 'langgraph:events:mock-fallback' } };
    installApi([{ id: 'run-1', workflow_type: 'run', result_available: true, result: recorded }]);
    render(<InteractiveConsole />);
    fireEvent.click(await screen.findByRole('button', { name: /Saved strategy title/ }));
    expect(screen.getByRole('button', { name: 'Field Events Agent', exact: true })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Branding Agent', exact: true })).toHaveAttribute('aria-pressed', 'false');
  });
  it('reopens the original response after login instead of reconstructing it from its title', async () => {
    installApi([{ id: 'run-1', selected_option: 'Saved strategy title', goal_statement: 'Original goal',
      workflow_type: 'run', result_available: true, result, created_at: '2026-11-15T10:00:00Z' }]);
    render(<InteractiveConsole />);
    fireEvent.click(await screen.findByRole('button', { name: /Saved strategy title/ }));
    expect(await screen.findByText(result.positioning.statement)).toBeVisible();
    expect(screen.getByText('Original generated summary')).toBeVisible();
  });

  it('lazy-loads full decision details from /api/decisions/<id> when /api/history returns slim rows', async () => {
    const slimRow = { id: 'run-1', selected_option: 'Saved strategy title', goal_statement: 'Original goal',
      workflow_type: 'run', result_available: true, result: null, created_at: '2026-11-15T10:00:00Z' };
    const fullRow = { ...slimRow, result };
    const fetchMock = vi.fn(async (url) => {
      const data = url === '/api/me' ? { authenticated: true, username: 'operator' }
        : url === '/api/history' ? { success: true, history: [slimRow] }
        : url === '/api/decisions/run-1' ? { success: true, decision: fullRow }
        : {};
      return { ok: true, status: 200, json: async () => data };
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<InteractiveConsole />);
    fireEvent.click(await screen.findByRole('button', { name: /Saved strategy title/ }));
    expect(await screen.findByText(result.positioning.statement)).toBeVisible();
    expect(fetchMock).toHaveBeenCalledWith('/api/decisions/run-1', expect.any(Object));
  });

  it('shows an honest unavailable state for a legacy record', async () => {
    installApi([{ id: 'old', selected_option: 'Legacy title', goal_statement: 'Old goal',
      workflow_type: 'legacy', result_available: false, result: null }]);
    render(<InteractiveConsole />);
    fireEvent.click(await screen.findByRole('button', { name: /Legacy title/ }));
    expect(await screen.findByText(/Original result unavailable/)).toBeVisible();
    expect(screen.queryByTitle('Download Markdown Report')).not.toBeInTheDocument();
  });

  it.each([
    ['chat', { reply: 'Original chat reply', recall: { memories: [], facts: [], graph: [] } }, 'Original chat reply'],
    ['triage', { answer: 'Original pair answer', views: [], recommended_action: 'Review both views' }, 'Original pair answer'],
  ])('reopens a saved %s without treating it as a positioning brief', async (kind, snapshot, text) => {
    installApi([{ id: kind, selected_option: `Saved ${kind} turn`, goal_statement: 'Original question',
      workflow_type: kind, result_available: true, result: snapshot }]);
    render(<InteractiveConsole />);
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(`Saved ${kind} turn`) }));
    expect(await screen.findByText(text)).toBeVisible();
  });
});

it('discards a pending run when switching agents and allows the newly selected agent to run', async () => {
  let finish;
  let signal;
  vi.stubGlobal('fetch', vi.fn((url, options) => {
    if (url === '/api/run') {
      signal = options.signal;
      return new Promise((resolve) => { finish = resolve; });
    }
    const data = url === '/api/me' ? { authenticated: true, username: 'operator' } : { history: [] };
    return Promise.resolve({ ok: true, json: async () => data });
  }));
  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('button', { name: 'Run Agent', exact: true }));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  fireEvent.click(screen.getByRole('button', { name: /PR.*Agent/ }));
  expect(screen.getByRole('button', { name: 'Run Agent', exact: true })).toBeEnabled();
  await act(async () => finish({ ok: true, json: async () => result }));
  expect(screen.queryByText(result.positioning.statement)).not.toBeInTheDocument();
  expect(signal.aborted).toBe(true);
});

it.each([
  ['branding', 'Branding Agent'], ['pr', 'PR Agent'], ['social', 'Social Agent'],
  ['product_marketing', 'Product Marketing Agent'], ['events', 'Field Events Agent'],
])('submits the actual %s specialist without a pretend client-selected model', async (agent, name) => {
  const fetch = vi.fn(async (url) => ({ ok: true, status: 200, json: async () =>
    url === '/api/me' ? { authenticated: true, username: 'operator' }
      : url === '/api/history' ? { history: [] }
      : url === '/api/run' ? { ...result, metrics: { source: 'mock', model: 'mock-fallback', total_tokens: null } }
      : { decision: { id: 'run-1', review_status: 'unreviewed', reviews: [] } },
  }));
  vi.stubGlobal('fetch', fetch);
  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('button', { name, exact: true }));
  fireEvent.click(screen.getByRole('button', { name: 'Run Agent', exact: true }));
  expect(await screen.findByText(result.positioning.statement)).toBeVisible();
  const [, options] = fetch.mock.calls.find(([url]) => url === '/api/run');
  expect(JSON.parse(options.body)).toEqual({ agent_type: agent, goal: expect.any(String) });
  expect(screen.getByText('Execution: Mock response')).toBeVisible();
  expect(screen.queryByText(/Gemini 3.8 Flash Active/)).not.toBeInTheDocument();
  expect(screen.queryByTitle('Attach PDF or Image for Analysis')).not.toBeInTheDocument();
});

it('reports a rejected export instead of downloading an error document', async () => {
  const row = { id: 'run-1', workflow_type: 'run', result_available: true, result };
  vi.stubGlobal('fetch', vi.fn(async (url) => ({
    ok: url !== '/api/export/markdown', status: url === '/api/export/markdown' ? 503 : 200,
    json: async () => url === '/api/me' ? { authenticated: true }
      : url === '/api/history' ? { history: [row] }
      : url === '/api/export/markdown' ? { message: 'Export unavailable', error: 'unavailable' }
      : { decision: { ...row, review_status: 'unreviewed', reviews: [] } },
  })));
  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('button', { name: /Saved strategy title/ }));
  fireEvent.click(screen.getByTitle('Download Markdown Report'));
  expect(await screen.findByRole('alert')).toHaveTextContent('Export unavailable');
});

it('clears the previous operator result when logging out and authenticating again', async () => {
  let historyRequests = 0;
  const row = { id: 'run-1', workflow_type: 'run', result_available: true, result };
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, status: 200, json: async () =>
    url === '/api/me' || url === '/api/login' ? { authenticated: true, username: 'operator' }
      : url === '/api/history' ? { history: historyRequests++ === 0 ? [row] : [] }
      : url.startsWith('/api/decisions/') ? { decision: { ...row, review_status: 'unreviewed', reviews: [] } }
      : { success: true },
  })));
  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('button', { name: /Saved strategy title/ }));
  fireEvent.click(screen.getByTitle('Sign out'));
  await screen.findByRole('button', { name: 'Authenticate Operator' });
  fireEvent.change(screen.getByLabelText('Operator Username'), { target: { value: 'other' } });
  fireEvent.change(screen.getByLabelText('Access Password'), { target: { value: 'test-password' } });
  fireEvent.click(screen.getByRole('button', { name: 'Authenticate Operator' }));
  await screen.findByRole('button', { name: 'Run Agent', exact: true });
  expect(screen.queryByText(result.positioning.statement)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Saved strategy title/ })).not.toBeInTheDocument();
});

it('loads editable starter briefs without making performance or compliance claims', async () => {
  installApi([]);
  render(<InteractiveConsole />);
  const prompts = [
    ['Positioning direction', 'Recommend a positioning direction using the available audience and competitor evidence'],
    ['Claim review', 'Review the proposed product claims and identify assumptions that need human review'],
    ['Product messaging', 'Recommend product messaging using confirmed features and clearly state missing evidence'],
    ['Event planning', 'Suggest a useful customer information event using the supplied goals and constraints'],
  ];
  for (const [name, goal] of prompts) {
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(name) }));
    expect(screen.getByRole('textbox', { name: 'Business Goal' })).toHaveValue(goal);
  }
  expect(screen.queryByText(/sub-50ms|SOC2|hyperscaler|GPU cloud/i)).not.toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => url === '/api/run')).toBe(false);
});

it('sends optional tenant on login, enforces viewer RBAC, paginates history, and reopens saved social_content', async () => {
  const socialRow = {
    id: 'sc-row-1',
    selected_option: 'Launch Thread',
    goal_statement: 'Draft thread',
    workflow_type: 'social_content',
    result_available: true,
    escalated: false,
    review_status: 'pending',
    result: {
      success: true,
      status: 'completed',
      content_type: 'social_x_thread',
      audience_persona: 'dev_community',
      decision: { id: 'sc-row-1', selected_option: 'Launch Thread', confidence: 'High', reasoning_source: 'langgraph:social:mock' },
      deliverable: {
        content_type: 'social_x_thread',
        topic_hook: 'Ship verifiable claims',
        posts: ['First verified post', 'Second verified post'],
        cta: 'Inspect the repo',
      },
    },
  };
  const page2Row = {
    id: 'page-2-row',
    selected_option: 'Second page decision',
    goal_statement: 'Earlier goal',
    workflow_type: 'run',
    result_available: false,
    review_status: 'approved',
  };
  const fetchMock = vi.fn(async (url) => {
    if (url === '/api/me') return { ok: true, status: 200, json: async () => ({ authenticated: false }) };
    if (url === '/api/login') {
      return { ok: true, status: 200, json: async () => ({ authenticated: true, username: 'viewer-user', role: 'viewer', tenant_id: 'acme' }) };
    }
    if (url === '/api/history') {
      return { ok: true, status: 200, json: async () => ({ success: true, history: [socialRow], total: 2, limit: 50, offset: 0, has_more: true, next_offset: 1 }) };
    }
    if (url === '/api/history?limit=50&offset=1') {
      return { ok: true, status: 200, json: async () => ({ success: true, history: [page2Row], total: 2, limit: 50, offset: 1, has_more: false, next_offset: null }) };
    }
    if (url.startsWith('/api/decisions/')) {
      return { ok: true, status: 200, json: async () => ({ decision: { ...socialRow, reviews: [] } }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  vi.stubGlobal('fetch', fetchMock);

  render(<InteractiveConsole />);
  fireEvent.change(await screen.findByLabelText('Operator Username'), { target: { value: 'viewer-user' } });
  fireEvent.change(screen.getByLabelText('Access Password'), { target: { value: 'pw' } });
  fireEvent.change(screen.getByLabelText('Workspace / Tenant (optional)'), { target: { value: 'acme' } });
  fireEvent.click(screen.getByRole('button', { name: 'Authenticate Operator' }));

  expect(await screen.findByText(/Read-only viewer role/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Run Agent', exact: true })).toBeDisabled();
  const [, loginOpts] = fetchMock.mock.calls.find(([url]) => url === '/api/login');
  expect(JSON.parse(loginOpts.body)).toEqual({ username: 'viewer-user', password: 'pw', tenant: 'acme' });

  fireEvent.click(await screen.findByRole('button', { name: /Launch Thread/ }));
  expect(await screen.findByText('Ship verifiable claims')).toBeVisible();
  expect(screen.getByText('First verified post')).toBeVisible();

  fireEvent.click(screen.getByRole('button', { name: 'Decision History' }));
  expect(await screen.findByText('Execution History (1 of 2)')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Load more decisions' }));
  expect(await screen.findAllByText('Second page decision')).toHaveLength(2);
  expect(screen.getByText('Execution History (2 of 2)')).toBeVisible();
});

it('shows workbench notice and grounding verification strip when returned', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url) => ({
    ok: true,
    status: 200,
    json: async () => url === '/api/me' ? { authenticated: true, username: 'op', role: 'admin' }
      : url === '/api/history' ? { history: [] }
        : url === '/api/run' ? {
          ...result,
          notice: 'Quota fallback active',
          grounding: { verified: true, supported_count: 3, unsupported_count: 0 },
        }
          : { decision: { id: 'run-1', review_status: 'unreviewed', reviews: [] } },
  })));
  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('button', { name: 'Run Agent', exact: true }));
  expect(await screen.findByText('Quota fallback active')).toBeVisible();
  expect(screen.getByText('supported: 3')).toBeVisible();
  expect(screen.getByText('unsupported: 0')).toBeVisible();
});

it('resets password using a reset token and returns to sign in', async () => {
  const fetchMock = vi.fn(async (url) => {
    if (url === '/api/me') return { ok: true, status: 200, json: async () => ({ authenticated: false }) };
    if (url === '/api/v1/auth/password-reset/confirm') {
      return { ok: true, status: 200, json: async () => ({ success: true }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  vi.stubGlobal('fetch', fetchMock);

  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('tab', { name: 'Reset token' }));
  fireEvent.change(screen.getByLabelText('Reset Token'), { target: { value: ' assay_rst_abc ' } });
  fireEvent.change(screen.getByLabelText('New Password'), { target: { value: ' reset passphrase 123 ' } });
  fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: ' reset passphrase 123 ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Reset Password' }));

  expect(await screen.findByText('Password reset complete. Sign in with your new password.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Authenticate Operator' })).toBeVisible();
  const [, opts] = fetchMock.mock.calls.find(([url]) => url === '/api/v1/auth/password-reset/confirm');
  expect(JSON.parse(opts.body)).toEqual({
    token: 'assay_rst_abc',
    new_password: ' reset passphrase 123 ',
  });
});

it('recovers account using a recovery code and shows remaining count', async () => {
  const fetchMock = vi.fn(async (url) => {
    if (url === '/api/me') return { ok: true, status: 200, json: async () => ({ authenticated: false }) };
    if (url === '/api/v1/auth/recover') {
      return { ok: true, status: 200, json: async () => ({ success: true, remaining_recovery_codes: 0 }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  vi.stubGlobal('fetch', fetchMock);

  render(<InteractiveConsole />);
  fireEvent.click(await screen.findByRole('tab', { name: 'Recovery code' }));
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'alice' } });
  fireEvent.change(screen.getByLabelText('Recovery Code'), { target: { value: 'assay_rc_1111-2222-3333-4444' } });
  fireEvent.change(screen.getByLabelText('New Password'), { target: { value: 'recovered pass phrase' } });
  fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: 'recovered pass phrase' } });
  fireEvent.click(screen.getByRole('button', { name: 'Recover Account' }));

  expect(await screen.findByText(/Account recovered\. 0 recovery codes remaining\./)).toBeVisible();
  expect(screen.getByText(/Generate fresh recovery codes after signing in\./)).toBeVisible();
  expect(screen.getByLabelText('Operator Username')).toHaveValue('alice');
  const [, opts] = fetchMock.mock.calls.find(([url]) => url === '/api/v1/auth/recover');
  expect(JSON.parse(opts.body)).toEqual({
    username: 'alice',
    recovery_code: 'assay_rc_1111-2222-3333-4444',
    new_password: 'recovered pass phrase',
  });
});

it('shows Account tab for all users and Users tab only for admin', async () => {
  let role = 'operator';
  vi.stubGlobal('fetch', vi.fn(async (url) => ({
    ok: true,
    status: 200,
    json: async () => url === '/api/me' ? { authenticated: true, username: 'alice', role }
      : url === '/api/history' ? { history: [] }
        : url === '/api/v1/users' ? { users: [] } : {},
  })));

  const { unmount } = render(<InteractiveConsole />);
  expect(await screen.findByRole('button', { name: 'Account Security' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'User Management' })).not.toBeInTheDocument();
  unmount();

  role = 'admin';
  render(<InteractiveConsole />);
  expect(await screen.findByRole('button', { name: 'Account Security' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'User Management' })).toBeVisible();
});
