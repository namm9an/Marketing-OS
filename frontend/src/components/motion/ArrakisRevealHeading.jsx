import { useEffect, useMemo, useRef } from 'react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import './arrakisRevealHeading.css';

if (typeof window !== 'undefined') {
  gsap.registerPlugin(ScrollTrigger);
}

/**
 * ArrakisRevealHeading — Smooth character-by-character tilted fade-rise wave reveal.
 * Matches the reference signature ("Trusted makers of indus[trial]") where each character
 * sweeps left-to-right from a gently tilted, dropped, muted-ash position into crisp bone-white.
 *
 * Preserves semantic screen-reader text, never breaks words mid-word, and renders static
 * immediately under `prefers-reduced-motion: reduce`.
 */
export function ArrakisRevealHeading({
  as: Tag = 'h2',
  text,
  id,
  className = '',
  trigger = 'scroll',
  start = 'top 86%',
  stagger = 0.022,
  duration = 0.68,
  ...rest
}) {
  const hostRef = useRef(null);
  const charRefs = useRef([]);

  const words = useMemo(() => String(text || '').split(' '), [text]);

  useEffect(() => {
    const host = hostRef.current;
    const chars = charRefs.current.filter(Boolean);
    if (!host || !chars.length) return undefined;

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      gsap.set(chars, { clearProps: 'all', opacity: 1, y: 0, rotate: 0 });
      return undefined;
    }

    gsap.killTweensOf(chars);
    gsap.set(chars, {
      opacity: 0.12,
      y: 14,
      rotate: 7,
      transformOrigin: '0% 85%',
    });

    const animateIn = () =>
      gsap.to(chars, {
        opacity: 1,
        y: 0,
        rotate: 0,
        duration,
        stagger,
        ease: 'power3.out',
        overwrite: 'auto',
      });

    let tween = null;
    let st = null;

    if (trigger === 'immediate') {
      tween = animateIn();
    } else {
      st = ScrollTrigger.create({
        trigger: host,
        start,
        once: true,
        onEnter: () => {
          tween = animateIn();
        },
      });
    }

    return () => {
      st?.kill();
      tween?.kill();
      gsap.killTweensOf(chars);
    };
  }, [text, trigger, start, stagger, duration]);

  charRefs.current = [];
  let charCursor = 0;

  return (
    <Tag
      ref={hostRef}
      id={id}
      className={`mos-ar-host${className ? ` ${className}` : ''}`}
      {...rest}
    >
      <span className="mos-ar-sr">{text}</span>
      <span className="mos-ar-visual" aria-hidden="true">
        {words.map((word, wIdx) => (
          <span key={`${word}-${wIdx}`} className="mos-ar-word">
            {Array.from(word).map((ch, cIdx) => {
              const idx = charCursor;
              charCursor += 1;
              return (
                <span
                  key={`${wIdx}-${cIdx}`}
                  ref={(el) => {
                    charRefs.current[idx] = el;
                  }}
                  className="mos-ar-char"
                >
                  {ch}
                </span>
              );
            })}
            {wIdx < words.length - 1 ? <span className="mos-ar-space">&nbsp;</span> : null}
          </span>
        ))}
      </span>
    </Tag>
  );
}
