import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

function createMatchMedia(reducedMotion = false) {
  return (query) => ({
    matches: reducedMotion && query.includes('reduced-motion'),
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  });
}

vi.hoisted(() => {
  if (typeof window !== 'undefined' && typeof window.matchMedia !== 'function') {
    window.matchMedia = (query) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    });
  }
});

import { RecordedRunProof } from './RecordedRunProof';

describe('RecordedRunProof', () => {
  const fetchSpy = vi.fn();

  beforeEach(() => {
    vi.useFakeTimers();
    fetchSpy.mockReset();
    vi.stubGlobal('fetch', fetchSpy);
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    window.matchMedia = createMatchMedia(false);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('starts idle with no auto-build, no handoff prompt, and zero network calls', () => {
    render(<RecordedRunProof catalog={null} />);

    expect(screen.getByRole('heading', { name: 'Results' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose an agent' })).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.queryByText(/Direct the next build/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Pause cursors/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Play cursors/i })).not.toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('opens all 6 manual agent pills and waits without auto-starting a build', () => {
    render(<RecordedRunProof catalog={null} />);

    fireEvent.click(screen.getByRole('button', { name: 'Choose an agent' }));

    const picker = screen.getByRole('group', { name: 'Choose an agent' });
    for (const label of ['Branding', 'PR & Policy', 'Product', 'Social', 'Field Events', 'Triage']) {
      expect(picker).toHaveTextContent(label);
    }
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.queryByText('03 · Product')).not.toBeInTheDocument();
  });

  it('builds Product on click and switches tabs to PR & Policy and Triage', () => {
    render(<RecordedRunProof catalog={null} />);

    fireEvent.click(screen.getByRole('button', { name: 'Choose an agent' }));
    fireEvent.click(screen.getByRole('button', { name: 'Product' }));

    expect(screen.getByText('03 · Product')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Two clear paths. Zero invented savings.' })).toBeVisible();
    expect(screen.getByText('90 Days')).toBeVisible();
    const productImg = screen.getByRole('img', { name: /Disassembled matte-black anodized smartphone/i });
    expect(productImg).toHaveAttribute('src', '/assets/editorial/swarm-product.jpg');

    const tabs = screen.getAllByRole('tab');
    expect(tabs).toHaveLength(6);

    fireEvent.click(screen.getByRole('tab', { name: 'PR & Policy' }));
    act(() => {
      vi.advanceTimersByTime(500);
    });

    expect(screen.getByText('02 · PR & Policy')).toBeVisible();
    expect(screen.getByText('zero-waste')).toBeVisible();
    expect(screen.getAllByText('FTC §260.4').length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole('tab', { name: 'Triage' }));
    act(() => {
      vi.advanceTimersByTime(500);
    });

    expect(screen.getByText('0 cross-writes')).toBeVisible();
    expect(screen.getByText('Reconciled: show repair and trade-in separately, held at CMO gate.')).toBeVisible();
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
