import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import Lenis from 'lenis';
import { useHomepageScroll } from './useHomepageScroll';

vi.mock('lenis', () => ({
  default: vi.fn(function () {
    this.isStopped = false;
    this.isScrolling = false;
    this.raf = vi.fn();
    this.unsubscribe = vi.fn();
    this.on = vi.fn(() => this.unsubscribe);
    this.stop = vi.fn(() => {
      this.isStopped = true;
      this.isScrolling = false;
    });
    this.start = vi.fn(() => { this.isStopped = false; });
    this.destroy = vi.fn();
  }),
}));

function setDesktopMotion(matches) {
  const media = new EventTarget();
  media.matches = matches;
  vi.stubGlobal('matchMedia', vi.fn(() => media));
  return media;
}

it('enables only for the desktop motion query and tears down on preference change or unmount', () => {
  const media = setDesktopMotion(false);
  const { unmount } = renderHook(useHomepageScroll);
  expect(Lenis).not.toHaveBeenCalled();
  expect(matchMedia).toHaveBeenCalledWith(
    expect.stringMatching(/min-width: 861px.*pointer: fine.*prefers-reduced-motion: no-preference/),
  );

  act(() => {
    media.matches = true;
    media.dispatchEvent(new Event('change'));
  });
  expect(Lenis).toHaveBeenCalledWith(expect.objectContaining({ anchors: false, syncTouch: false }));
  const first = Lenis.mock.instances.at(-1);

  act(() => {
    media.matches = false;
    media.dispatchEvent(new Event('change'));
  });
  expect(first.destroy).toHaveBeenCalledOnce();
  expect(first.unsubscribe).toHaveBeenCalledOnce();

  act(() => {
    media.matches = true;
    media.dispatchEvent(new Event('change'));
  });
  const second = Lenis.mock.instances.at(-1);
  expect(second).not.toBe(first);
  unmount();
  expect(second.destroy).toHaveBeenCalledOnce();
});

it('pauses the document and leaves nested scroll native until the open dialog closes or is removed', async () => {
  setDesktopMotion(true);
  renderHook(useHomepageScroll);
  const instance = Lenis.mock.instances.at(-1);
  const { prevent } = Lenis.mock.calls.at(-1)[0];
  const modal = document.createElement('dialog');
  const child = document.createElement('div');
  modal.append(child);
  document.body.append(modal);

  try {
    modal.setAttribute('open', '');
    await waitFor(() => expect(instance.isStopped).toBe(true));
    expect(prevent(modal)).toBe(true);
    expect(prevent(child)).toBe(true);
    modal.removeAttribute('open');
    await waitFor(() => expect(instance.isStopped).toBe(false));
    expect(prevent(modal)).toBe(false);
    expect(prevent(child)).toBe(false);

    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    await waitFor(() => expect(instance.isStopped).toBe(true));
    expect(prevent(modal)).toBe(true);
  } finally {
    modal.remove();
  }
  await waitFor(() => expect(instance.isStopped).toBe(false));
});

it('syncs Lenis through GSAP ticker and interrupts an active glide on native history navigation', async () => {
  const { default: gsap } = await import('gsap');
  const addSpy = vi.spyOn(gsap.ticker, 'add');
  const removeSpy = vi.spyOn(gsap.ticker, 'remove');

  setDesktopMotion(true);
  const { unmount } = renderHook(useHomepageScroll);
  const instance = Lenis.mock.instances.at(-1);

  expect(instance.on).toHaveBeenCalledWith('scroll', expect.any(Function));
  expect(addSpy).toHaveBeenCalledWith(expect.any(Function), false, true);

  // Idle popstate should not stop/restart Lenis
  instance.stop.mockClear();
  window.dispatchEvent(new PopStateEvent('popstate'));
  expect(instance.stop).not.toHaveBeenCalled();

  // Active smooth glide should be interrupted cleanly and left unstopped
  instance.isScrolling = 'smooth';
  window.dispatchEvent(new PopStateEvent('popstate'));
  expect(instance.stop).toHaveBeenCalledOnce();
  expect(instance.isStopped).toBe(false);

  unmount();
  expect(removeSpy).toHaveBeenCalled();
  addSpy.mockRestore();
  removeSpy.mockRestore();
});
