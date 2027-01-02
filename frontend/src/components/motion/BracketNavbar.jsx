import { useEffect, useRef, useState } from 'react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { ArrowUpRight } from 'lucide-react';
import { SpiderWrap } from '../foundation/SpiderWrap';
import './bracketNavbar.css';

if (typeof window !== 'undefined') {
  gsap.registerPlugin(ScrollTrigger);
}

const DOCK_SCROLL_DISTANCE = 320;
const DOCK_MAX_WIDTH = 880;
const DOCK_MIN_VIEWPORT = 960;

/**
 * Architectural bracketed frosted-glass navbar `[ ... ]` with GPU-pure
 * scroll-scrubbed contraction (transform + opacity + clip-path only; zero layout thrash).
 */
export function BracketNavbar({
  brandName = 'Assay',
  items = [],
  onOpenConsole,
  ariaLabel = 'Showcase',
}) {
  const headerRef = useRef(null);
  const frameRef = useRef(null);
  const glassRef = useRef(null);
  const leftBracketRef = useRef(null);
  const rightBracketRef = useRef(null);
  const brandSlotRef = useRef(null);
  const actionsRef = useRef(null);
  const [activeHref, setActiveHref] = useState(() =>
    typeof window !== 'undefined' ? window.location.hash || '' : '',
  );

  useEffect(() => {
    const syncHash = () => setActiveHref(window.location.hash || '');
    window.addEventListener('hashchange', syncHash);
    window.addEventListener('popstate', syncHash);

    const targets = items
      .map((item) => document.getElementById(item.href.slice(1)))
      .filter(Boolean);

    let observer = null;
    if (targets.length && window.IntersectionObserver) {
      observer = new IntersectionObserver(
        (entries) => {
          const visible = entries
            .filter((entry) => entry.isIntersecting)
            .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
          if (visible?.target?.id) setActiveHref(`#${visible.target.id}`);
        },
        { rootMargin: '-25% 0px -55% 0px', threshold: [0.05, 0.2, 0.5] },
      );
      targets.forEach((target) => observer.observe(target));
    }

    return () => {
      window.removeEventListener('hashchange', syncHash);
      window.removeEventListener('popstate', syncHash);
      observer?.disconnect();
    };
  }, [items]);

  useEffect(() => {
    const header = headerRef.current;
    const frame = frameRef.current;
    const glass = glassRef.current;
    const leftBracket = leftBracketRef.current;
    const rightBracket = rightBracketRef.current;
    const brandSlot = brandSlotRef.current;
    const actions = actionsRef.current;
    if (!header || !frame || !glass || !leftBracket || !rightBracket || !brandSlot || !actions) {
      return undefined;
    }

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    let maxInset = 0;
    let lastRawProgress = 0;

    const measureInset = () => {
      if (window.innerWidth <= DOCK_MIN_VIEWPORT) {
        maxInset = 0;
      } else {
        const frameWidth = frame.offsetWidth || 0;
        const targetWidth = Math.min(frameWidth, DOCK_MAX_WIDTH);
        maxInset = Math.max(0, (frameWidth - targetWidth) / 2);
      }
    };

    const applyProgress = (rawProgress) => {
      lastRawProgress = rawProgress;
      const p = Math.max(0, Math.min(1, rawProgress));
      const eased = reduced ? (p > 0.25 ? 1 : 0) : 1 - Math.pow(1 - p, 2.2);
      const inset = maxInset * eased;
      const insetStr = inset.toFixed(1);
      const liftY = ((1 - eased) * 4).toFixed(1);
      const bracketScale = (0.4 + 0.6 * eased).toFixed(3);
      const opacityStr = eased.toFixed(3);

      frame.style.transform = `translate3d(0, ${liftY}px, 0)`;
      glass.style.opacity = opacityStr;
      glass.style.clipPath = `inset(0 ${insetStr}px)`;
      leftBracket.style.opacity = opacityStr;
      leftBracket.style.transform = `translate3d(${insetStr}px, 0, 0) scaleX(${bracketScale})`;
      rightBracket.style.opacity = opacityStr;
      rightBracket.style.transform = `translate3d(-${insetStr}px, 0, 0) scaleX(${bracketScale})`;
      brandSlot.style.transform = `translate3d(${insetStr}px, 0, 0)`;
      actions.style.transform = `translate3d(-${insetStr}px, 0, 0)`;
      header.dataset.docked = p > 0.15 ? 'true' : 'false';
    };

    measureInset();
    applyProgress((window.scrollY || 0) / DOCK_SCROLL_DISTANCE);

    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      measureInset();
      applyProgress(lastRawProgress);
    });
    ro?.observe(frame);

    const trigger = ScrollTrigger.create({
      start: 0,
      end: DOCK_SCROLL_DISTANCE,
      scrub: true,
      onUpdate: (self) => {
        applyProgress(self.progress);
      },
    });

    // Automatic dark-ink navbar adaptation whenever the topmost [data-nav-surface] chapter behind the navbar is light
    let surfaceRaf = 0;
    const syncSurface = () => {
      surfaceRaf = 0;
      const probeY = 44;
      const surfaces = document.querySelectorAll('[data-nav-surface]');
      for (let i = surfaces.length - 1; i >= 0; i -= 1) {
        const r = surfaces[i].getBoundingClientRect();
        if (r.top <= probeY && r.bottom > probeY) {
          header.dataset.surface = surfaces[i].dataset.navSurface || 'dark';
          return;
        }
      }
      header.dataset.surface = 'dark';
    };

    const scheduleSurface = () => {
      if (!surfaceRaf) {
        surfaceRaf = window.requestAnimationFrame(syncSurface);
      }
    };

    syncSurface();
    window.addEventListener('scroll', scheduleSurface, { passive: true });
    window.addEventListener('resize', scheduleSurface, { passive: true });

    return () => {
      if (surfaceRaf) window.cancelAnimationFrame(surfaceRaf);
      window.removeEventListener('scroll', scheduleSurface);
      window.removeEventListener('resize', scheduleSurface);
      ro?.disconnect();
      trigger.kill();
    };
  }, []);

  function handleConsoleClick(event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button) return;
    if (onOpenConsole) {
      event.preventDefault();
      onOpenConsole();
    }
  }

  return (
    <header
      ref={headerRef}
      className="mos-navbar"
      data-mos-navbar
      data-docked="false"
    >
      <div ref={frameRef} className="mos-navbar-frame">
        <span ref={glassRef} className="mos-navbar-glass" aria-hidden="true" />
        <span ref={leftBracketRef} className="mos-navbar-bracket mos-navbar-bracket-left" aria-hidden="true" />
        <div className="mos-navbar-bar">
          <div ref={brandSlotRef} className="mos-navbar-brand-slot">
            <a className="mos-navbar-brand" href="#top">
              <span className="mos-navbar-mark" aria-hidden="true" />
              <span className="mos-navbar-brand-text">{brandName}</span>
            </a>
          </div>

          <nav className="mos-navbar-nav" aria-label={ariaLabel}>
            {items.map((item) => {
              const isActive = activeHref === item.href;
              return (
                <a
                  key={item.href}
                  href={item.href}
                  className={`mos-navbar-link${isActive ? ' is-active' : ''}`}
                  aria-current={isActive ? 'location' : undefined}
                  onClick={() => setActiveHref(item.href)}
                >
                  <span className="mos-navbar-link-dot" aria-hidden="true" />
                  <span>{item.label}</span>
                </a>
              );
            })}
          </nav>

          <div ref={actionsRef} className="mos-navbar-actions">
            <SpiderWrap className="mos-navbar-spider">
              <a
                className="mos-navbar-cta"
                href="/console"
                onClick={handleConsoleClick}
              >
                <span>Open console</span>
                <ArrowUpRight size={14} strokeWidth={2} aria-hidden="true" />
              </a>
            </SpiderWrap>
          </div>
        </div>
        <span ref={rightBracketRef} className="mos-navbar-bracket mos-navbar-bracket-right" aria-hidden="true" />
      </div>
    </header>
  );
}
