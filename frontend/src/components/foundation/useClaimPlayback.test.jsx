import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { useClaimPlayback } from './useClaimPlayback';

function rehearse({ reduced = false, enabled = true } = {}) {
  let intersect;
  vi.stubGlobal('IntersectionObserver', class {
    constructor(callback) { intersect = callback; }
    observe() {}
    disconnect() {}
  });
  const media = Object.assign(new EventTarget(), { matches: reduced });
  vi.stubGlobal('matchMedia', () => media);
  const frames = new Map();
  let now = 0, nextId = 0;
  vi.spyOn(performance, 'now').mockImplementation(() => now);
  vi.stubGlobal('requestAnimationFrame', callback => {
    frames.set(++nextId, callback);
    return nextId;
  });
  vi.stubGlobal('cancelAnimationFrame', id => frames.delete(id));
  const stage = { current: document.createElement('article') };
  const hook = renderHook(({ available }) => useClaimPlayback(stage, available), {
    initialProps: { available: enabled }, wrapper: StrictMode,
  });
  function advance(ms) {
    now += ms;
    act(() => {
      // Browser callbacks scheduled during this frame belong to the next frame.
      const queued = [...frames.values()];
      frames.clear();
      for (const draw of queued) draw(now);
    });
  }
  function preferReduced(matches) {
    act(() => {
      media.matches = matches;
      media.dispatchEvent(new Event('change'));
    });
  }
  function hideStage() {
    act(() => intersect([{ isIntersecting: false }]));
  }
  return { ...hook, frames, advance, preferReduced, hideStage, style: stage.current.style };
}

it('preserves an unfinished tether stroke across pause and resumes from that elapsed time', () => {
  const { result, style, frames, advance, hideStage, unmount } = rehearse();
  expect(frames.size).toBe(1);
  advance(2100);
  expect(result.current.beat).toBe(2);
  const offset = Number(style.getPropertyValue('--tether-offset'));
  expect(offset).toBeGreaterThan(0);
  expect(offset).toBeLessThan(1);
  act(() => result.current.pause());
  advance(60000);
  expect(Number(style.getPropertyValue('--tether-offset'))).toBe(offset);
  expect(frames.size).toBe(0);
  act(() => result.current.play());
  advance(100);
  const resumed = Number(style.getPropertyValue('--tether-offset'));
  expect(resumed).toBeLessThan(offset);
  expect(resumed).toBeGreaterThan(0);
  advance(5000);
  expect(result.current.mode).toBe('complete');
  expect(result.current.beat).toBe(3);
  expect(frames.size).toBe(0);
  act(() => result.current.play(true));
  expect(result.current.beat).toBe(1);
  expect(frames.size).toBe(1);
  hideStage();
  expect(result.current.mode).toBe('paused');
  expect(frames.size).toBe(0);
  act(() => result.current.play());
  unmount();
  expect(frames.size).toBe(0);
});

it('cancels superseded frames on seek, preference changes, and loss of usable data', () => {
  const { frames, result, rerender, preferReduced, advance } = rehearse({ enabled: false });
  expect(result.current.mode).toBe('poster');
  expect(frames.size).toBe(0);
  rerender({ available: true });
  act(() => {
    result.current.play(true);
    result.current.play(true);
  });
  expect(frames.size).toBe(1);
  act(() => result.current.seek(2));
  expect(frames.size).toBe(0);
  expect(result.current.beat).toBe(3);
  act(() => result.current.play(true));
  preferReduced(true);
  advance(10000);
  expect(result.current.mode).toBe('poster');
  expect(result.current.beat).toBe(3);
  expect(frames.size).toBe(0);
  preferReduced(false);
  expect(frames.size).toBe(0);
  act(() => result.current.play(true));
  expect(frames.size).toBe(1);
  rerender({ available: false });
  expect(result.current.mode).toBe('poster');
  expect(frames.size).toBe(0);
});
