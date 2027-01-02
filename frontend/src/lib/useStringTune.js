import { useEffect } from 'react';
import {
  StringCursor,
  StringGlide,
  StringLazy,
  StringLerp,
  StringMagnetic,
  StringParallax,
  StringProgress,
  StringSplit,
  StringSpotlight,
  StringTune,
} from '@fiddle-digital/string-tune';
import { useMediaQuery } from './useMediaQuery';

let modulesRegistered = false;
let activeRefs = 0;

const desktopMotion = '(min-width: 861px) and (pointer: fine) and (prefers-reduced-motion: no-preference)';

/**
 * Bootstraps @fiddle-digital/string-tune once for the showcase shell at native
 * monitor refresh (`start(0)`), keeping native/Lenis scroll ownership intact
 * (`scrollDesktopMode = 'default'`, `scrollMobileMode = 'default'`).
 * Desktop fine-pointer motion only; disabled on narrow touch & reduced-motion viewports.
 */
export function useStringTune() {
  const enabled = useMediaQuery(desktopMotion);

  useEffect(() => {
    if (typeof window === 'undefined' || !enabled) return undefined;

    const instance = StringTune.getInstance();
    if (!modulesRegistered) {
      instance.scrollDesktopMode = 'default';
      instance.scrollMobileMode = 'default';
      instance.PositionTrackerVisible = false;
      instance.FPSTrackerVisible = false;

      instance.use(StringLazy);
      instance.use(StringParallax);
      instance.use(StringProgress);
      instance.use(StringLerp);
      instance.use(StringGlide);
      instance.use(StringCursor);
      instance.use(StringMagnetic);
      instance.use(StringSpotlight);
      instance.use(StringSplit);
      modulesRegistered = true;
    }

    window.StringTuneContext = instance;
    if (activeRefs === 0) {
      instance.start(0);
    } else if (typeof instance.onDOMChanged === 'function') {
      instance.onDOMChanged();
    }
    activeRefs += 1;

    const rafId = window.requestAnimationFrame(() => {
      if (typeof instance.onDOMChanged === 'function') instance.onDOMChanged();
      if (typeof instance.onResize === 'function') instance.onResize();
    });

    return () => {
      window.cancelAnimationFrame(rafId);
      activeRefs = Math.max(0, activeRefs - 1);
      if (activeRefs === 0 && typeof instance.destroy === 'function') {
        instance.destroy();
        modulesRegistered = false;
      }
    };
  }, [enabled]);
}
