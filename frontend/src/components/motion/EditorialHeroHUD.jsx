import { useEffect, useRef } from 'react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { ArrowDown } from 'lucide-react';
import VectorWordmark from '../foundation/VectorWordmark';
import { InteractiveButton } from '../foundation/InteractiveButton';
import { HeroFluidRevealCanvas } from './HeroFluidRevealCanvas';
import { AsciiField } from './AsciiField';
import './editorialHeroHUD.css';

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  gsap.registerPlugin(ScrollTrigger);
}

const HERO_SUBTITLE = 'Launch across five channels — without an unverified claim slipping through.';
const HERO_SUBTITLE_WORDS = HERO_SUBTITLE.split(' ');

/**
 * Band 1 · Full-bleed sticky Hero for Assay:
 * - 2048x1080 Krea-enhanced metallic foil Iris engraving on pure #09090b
 * - WebGL2 organic liquid-blob cursor reveal exposing the 1:1 forensic bone-white X-Ray blueprint
 * - Clean 2-line conversion hook with a once-only 1.2s ease-out staggered arrival reveal
 * - Sticky full-viewport base that gently recedes as Screen 2 (`#agents`) glides cleanly up over it
 */
export function EditorialHeroHUD({ brandName = 'Assay' }) {
  const sectionRef = useRef(null);
  const stageRef = useRef(null);
  const mediaRef = useRef(null);
  const copyRef = useRef(null);

  // True multi-layer depth parallax: distant portals lag slowly behind faster foreground copy as Screen 2 enters
  useEffect(() => {
    const section = sectionRef.current;
    const stage = stageRef.current;
    const media = mediaRef.current;
    const copy = copyRef.current;
    if (!section || !stage || !media || !copy) return undefined;

    const mm = gsap.matchMedia();
    mm.add('(min-width: 861px) and (prefers-reduced-motion: no-preference)', () => {
      const nextBand = document.getElementById('agents') || document.getElementById('problem');
      if (!nextBand) return undefined;

      const tl = gsap.timeline({
        scrollTrigger: {
          trigger: nextBand,
          start: 'top bottom',
          end: 'top top',
          scrub: true,
        },
      });

      tl.fromTo(media, { yPercent: 0, scale: 1 }, { yPercent: 8, scale: 1.045, ease: 'none' }, 0);
      tl.fromTo(copy, { y: 0, opacity: 1 }, { y: -116, opacity: 0.24, ease: 'none' }, 0);
      tl.fromTo(stage, { scale: 1 }, { scale: 0.96, ease: 'none' }, 0);

      return () => {
        tl.scrollTrigger?.kill();
        tl.kill();
      };
    });

    return () => {
      mm.revert();
    };
  }, []);

  return (
    <section
      ref={sectionRef}
      className="mos-hero"
      aria-label="Opening"
      data-hero-dark="true"
    >
      <div ref={stageRef} className="mos-hero-stage">
        {/* Full-bleed WebGL2 organic liquid-blob X-Ray reveal over metallic foil Iris + micro-ASCII in black void */}
        <div ref={mediaRef} className="mos-hero-media">
          <HeroFluidRevealCanvas containerRef={sectionRef} />
          <div className="mos-hero-scrim" aria-hidden="true" />
          <AsciiField
            maskImageUrl="/assets/editorial/hero-iris-base.webp"
            maskFallbackUrl="/assets/editorial/hero-iris-base.jpg"
            cell={6}
            colors={['#542d21', '#d93817', '#ebe7dd']}
            className="mos-hero-ascii-field"
          />
        </div>

        {/* Clean 1.2s staggered arrival over Obsidian Negative Space */}
        <div className="mos-hero-inner">
          <div ref={copyRef} className="mos-hero-copy">
            <div className="mos-hero-title-group">
              <div className="mos-hero-enter-title">
                <VectorWordmark text={brandName} className="mos-hero-wordmark" />
              </div>
              <p className="mos-hero-title-sub" aria-label={HERO_SUBTITLE}>
                {HERO_SUBTITLE_WORDS.map((word, idx) => (
                  <span
                    key={`${word}-${idx}`}
                    aria-hidden="true"
                    className="mos-hero-enter-word"
                    style={{ '--word-delay': `${240 + idx * 30}ms` }}
                  >
                    {word}
                    {idx < HERO_SUBTITLE_WORDS.length - 1 ? '\u00A0' : ''}
                  </span>
                ))}
              </p>
            </div>

            <div className="mos-hero-actions mos-hero-enter-cta">
              <InteractiveButton
                as="a"
                href="#agents-stack"
                label="Explore the agents"
                icon={ArrowDown}
                variant="secondary"
                spider
                className="mos-hero-spider-btn"
              />
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
