import { useCallback, useLayoutEffect, useRef, useState } from 'react';

// Reading holds are part of the score. Seeking a beat lands on its settled pose.
const SCORE = [
  { start: 0, settled: 650 },
  { start: 1650, settled: 2980 },
  { start: 3520, settled: 4760 },
];
const END = 5400;
const motionQuery = '(prefers-reduced-motion: reduce)';
const segment = (time, start, end) => Math.max(0, Math.min(1, (time - start) / (end - start)));

export function useClaimPlayback(stage, enabled, restoreReadingFocus) {
  const [mode, setMode] = useState('poster');
  const [beat, setBeat] = useState(3);
  const [reduced, setReduced] = useState(false);
  const clock = useRef({ elapsed: 0, frame: 0, startedAt: null, beat: 3 });

  const draw = useCallback(time => {
    const state = clock.current;
    state.elapsed = Math.min(time, END);
    const index = state.elapsed >= SCORE[2].start ? 3 : state.elapsed >= SCORE[1].start ? 2 : 1;
    if (state.beat !== index) {
      state.beat = index;
      setBeat(index);
    }
    const style = stage.current?.style;
    if (!style) return;
    const entry = segment(time, 0, SCORE[0].settled);
    style.setProperty('--claim-entry', (1 - entry) ** 3);
    style.setProperty('--tether-offset', 1 - segment(time, SCORE[1].start, 2660));
    style.setProperty('--bracket-offset', 1 - segment(time, 2520, SCORE[1].settled));
    style.setProperty('--upper-offset', 1 - segment(time, SCORE[2].start, 4160));
    style.setProperty('--lower-offset', 1 - segment(time, 3910, SCORE[2].settled));
  }, [stage]);

  const cancel = useCallback(() => {
    const state = clock.current;
    if (state.frame) cancelAnimationFrame(state.frame);
    state.frame = 0;
    state.startedAt = null;
  }, []);

  const play = useCallback((restart = false) => {
    if (!enabled || window.matchMedia(motionQuery).matches) return;
    cancel();
    const state = clock.current;
    draw(restart || state.elapsed >= END ? 0 : state.elapsed);
    state.startedAt = performance.now() - state.elapsed;
    setMode('playing');
    function tick(now) {
      draw(now - state.startedAt);
      if (state.elapsed >= END) {
        cancel();
        setMode('complete');
      } else {
        state.frame = requestAnimationFrame(tick);
      }
    }
    state.frame = requestAnimationFrame(tick);
  }, [cancel, draw, enabled]);

  const pause = useCallback(() => {
    const state = clock.current;
    if (state.startedAt !== null) draw(performance.now() - state.startedAt);
    cancel();
    setMode(state.elapsed >= END ? 'complete' : 'paused');
  }, [cancel, draw]);

  const seek = index => {
    cancel();
    draw(SCORE[index].settled);
    setMode('paused');
  };

  useLayoutEffect(() => {
    if (!enabled) {
      cancel();
      draw(END);
      setMode('poster');
      return;
    }
    const media = window.matchMedia(motionQuery);
    function poster() {
      cancel();
      draw(END);
      setMode('poster');
      if (media.matches) restoreReadingFocus?.();
      setReduced(media.matches);
    }
    if (!media.matches && !document.hidden) play(true);
    else poster();
    // Restoring motion preference allows explicit replay, never unexpected autoplay.
    function suspend() {
      if (clock.current.startedAt !== null) pause();
    }
    function onVisibility() {
      if (document.hidden) suspend();
    }
    const observer = new IntersectionObserver(entries => {
      if (!entries.at(-1).isIntersecting) suspend();
    });
    observer.observe(stage.current);
    document.addEventListener('visibilitychange', onVisibility);
    media.addEventListener('change', poster);
    return () => {
      cancel();
      observer.disconnect();
      document.removeEventListener('visibilitychange', onVisibility);
      media.removeEventListener('change', poster);
    };
  }, [enabled, play, pause, draw, cancel, stage, restoreReadingFocus]);

  return { mode, beat, reduced, play, pause, seek };
}
