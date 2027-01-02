import { useLayoutEffect } from 'react';
import Lenis from 'lenis';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { useMediaQuery } from './useMediaQuery';
import './homepage-scroll.css';

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  gsap.registerPlugin(ScrollTrigger);
}

const desktopMotion = '(min-width: 861px) and (pointer: fine) and (prefers-reduced-motion: no-preference)';
const openDialog = 'dialog[open], [role="dialog"][aria-modal="true"]';
const scrollKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ']);

let activeLenis = null;

/**
 * Smoothly scroll the document using the active Lenis instance on desktop,
 * falling back to native scrolling on mobile or reduced-motion environments.
 */
export function smoothScrollTo(target, options = {}) {
  if (activeLenis) {
    activeLenis.scrollTo(target, {
      duration: 1.05,
      easing: (t) => 1 - Math.pow(1 - t, 3),
      ...options,
    });
    return;
  }
  if (typeof target === 'number' && typeof window !== 'undefined') {
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    window.scrollTo({ top: Math.round(target), behavior: reduced ? 'auto' : 'smooth' });
  }
}

/**
 * Synchronously realign Lenis + DOM scroll without animation (e.g. syncing a sticky
 * runway to an auto-assembled visual state with zero on-screen jump).
 */
export function jumpScrollTo(target) {
  if (activeLenis) {
    activeLenis.scrollTo(target, { immediate: true, force: true });
    return;
  }
  if (typeof target === 'number' && typeof window !== 'undefined') {
    window.scrollTo({ top: Math.round(target), behavior: 'instant' });
  }
}

/**
 * Smooth desktop scroll transport powered by Lenis and driven directly by GSAP's
 * ticker so ScrollTrigger parallax/scrub timelines stay locked in sync at native Hz.
 */
export function useHomepageScroll() {
  const enabled = useMediaQuery(desktopMotion);

  useLayoutEffect(() => {
    if (!enabled) return undefined;

    const lenis = new Lenis({
      smoothWheel: true,
      syncTouch: false,
      anchors: false,
      lerp: 0.085,
      wheelMultiplier: 1.0,
      prevent: (element) => Boolean(element?.closest?.(openDialog)),
    });

    activeLenis = lenis;

    const unsubscribeScroll = lenis.on('scroll', () => {
      ScrollTrigger.update();
    });

    function onGsapTick(time) {
      lenis.raf(time * 1000);
    }

    gsap.ticker.add(onGsapTick, false, true);
    gsap.ticker.lagSmoothing(0);

    function syncDialog() {
      if (document.querySelector(openDialog)) {
        lenis.stop();
      } else {
        lenis.start();
      }
    }

    function interruptGlide() {
      if (!lenis.isScrolling) return;
      lenis.stop();
      lenis.start();
    }

    function followLink(event) {
      if (
        event.target instanceof Element
        && event.target.closest('a[href], [data-scroll-interrupt]')
      ) {
        interruptGlide();
      }
    }

    function useNativeKeys(event) {
      if (scrollKeys.has(event.key)) interruptGlide();
    }

    const dialogObserver = new MutationObserver(syncDialog);
    dialogObserver.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['open', 'aria-modal'],
    });
    syncDialog();
    window.addEventListener('click', followLink, true);
    window.addEventListener('keydown', useNativeKeys, true);
    window.addEventListener('hashchange', interruptGlide);
    window.addEventListener('popstate', interruptGlide);

    return () => {
      dialogObserver.disconnect();
      window.removeEventListener('click', followLink, true);
      window.removeEventListener('keydown', useNativeKeys, true);
      window.removeEventListener('hashchange', interruptGlide);
      window.removeEventListener('popstate', interruptGlide);
      gsap.ticker.remove(onGsapTick);
      unsubscribeScroll();
      if (activeLenis === lenis) activeLenis = null;
      lenis.destroy();
    };
  }, [enabled]);
}
