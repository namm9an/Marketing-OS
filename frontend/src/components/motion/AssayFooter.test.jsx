import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AssayFooter } from './AssayFooter';

class MockIntersectionObserver {
  observe() {}
  disconnect() {}
  unobserve() {}
}

describe('AssayFooter', () => {
  beforeEach(() => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    window.matchMedia = (query) => ({
      matches: query.includes('reduced-motion'),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders the editorial statement, ASSAY vault wordmark, and handles Open console click', () => {
    const onOpenConsole = vi.fn();
    render(<AssayFooter onOpenConsole={onOpenConsole} />);

    expect(screen.getByRole('heading', { name: 'Bring one brief. Inspect every claim.' })).toBeVisible();
    expect(screen.getByText('ASSAY')).toBeInTheDocument();

    const cta = screen.getByRole('link', { name: 'Open console' });
    fireEvent.click(cta);
    expect(onOpenConsole).toHaveBeenCalledTimes(1);
  });
});
