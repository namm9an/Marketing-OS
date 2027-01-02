import { useLayoutEffect, useRef } from 'react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { ArrakisRevealHeading } from './ArrakisRevealHeading';
import './atmosphericInterlude.css';

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  gsap.registerPlugin(ScrollTrigger);
}

/**
 * Threshold Interlude · Full-bleed sticky statement inside `#threshold-results-runway`.
 * - Dissolves `#platform-walkthrough` as the runway enters.
 * - Zooms WAY out into a small blurry centered card (`scale: 1 → 0.34 → 0.28`, `blur: 0 → 14 → 22px`)
 *   before cross-swapping in-place into `Results`.
 */
export function AtmosphericInterlude() {
  const sectionRef = useRef(null);
  const stageRef = useRef(null);

  useLayoutEffect(() => {
    const section = sectionRef.current;
    const stage = stageRef.current;
    if (!section || !stage) return undefined;

    const mm = gsap.matchMedia();
    mm.add('(min-width: 861px) and (prefers-reduced-motion: no-preference)', () => {
      const triggers = [];
      const runway = document.getElementById('threshold-results-runway');
      const prevBand = document.getElementById('platform-walkthrough');

      // Timeline 1: dissolve `#platform-walkthrough` as threshold runway enters
      if (prevBand && runway) {
        const dissolveTl = gsap.timeline({
          scrollTrigger: {
            trigger: runway,
            start: 'top bottom',
            end: 'top 15%',
            scrub: true,
          },
        });
        dissolveTl.fromTo(
          prevBand,
          { opacity: 1, scale: 1, y: 0, filter: 'blur(0px)', transformOrigin: 'center bottom' },
          { opacity: 0.12, scale: 0.94, y: -28, filter: 'blur(4px)', ease: 'none' },
          0,
        );
        if (dissolveTl.scrollTrigger) triggers.push(dissolveTl.scrollTrigger);
      }

      // Timeline 2: in-place zoom-out to small centered blurry card, then dissolve & hide at center swap
      if (runway) {
        const syncVisibility = (p) => {
          stage.style.visibility = p >= 0.58 ? 'hidden' : 'visible';
        };

        const morphTl = gsap.timeline({
          scrollTrigger: {
            trigger: runway,
            start: 'top top',
            end: 'bottom bottom',
            scrub: true,
            onUpdate: (self) => syncVisibility(self.progress),
            onRefresh: (self) => syncVisibility(self.progress),
          },
        });

        morphTl.fromTo(
          stage,
          {
            scale: 1,
            borderRadius: 0,
            borderColor: 'rgba(244, 243, 239, 0)',
            filter: 'blur(0px)',
            opacity: 1,
          },
          {
            scale: 0.34,
            borderRadius: 28,
            borderColor: 'rgba(244, 243, 239, 0.22)',
            filter: 'blur(14px)',
            opacity: 0.72,
            duration: 0.44,
            ease: 'power2.inOut',
          },
          0,
        );

        morphTl.to(
          stage,
          {
            scale: 0.28,
            filter: 'blur(22px)',
            opacity: 0,
            duration: 0.14,
            ease: 'power1.in',
          },
          0.44,
        );

        // Hold invisible through the remaining zoom-in half of the unified 1.0 timeline
        morphTl.to({}, { duration: 0.42 }, 0.58);

        if (morphTl.scrollTrigger) {
          syncVisibility(morphTl.scrollTrigger.progress);
          triggers.push(morphTl.scrollTrigger);
        }
      }

      return () => {
        triggers.forEach((st) => st.kill());
        if (prevBand) {
          gsap.set(prevBand, { clearProps: 'transform,opacity,filter,transformOrigin' });
        }
        gsap.set(stage, { clearProps: 'transform,borderRadius,borderColor,filter,opacity,visibility' });
      };
    });

    return () => {
      mm.revert();
    };
  }, []);

  return (
    <section
      ref={sectionRef}
      id="problem"
      className="mos-interlude"
      aria-labelledby="mos-interlude-title"
    >
      <div ref={stageRef} className="mos-interlude-stage">
        <div
          className="mos-interlude-media"
          string="parallax[]"
          string-parallax="0.38"
          aria-hidden="true"
        >
          <picture>
            <source srcSet="/assets/editorial/interlude-field.webp" type="image/webp" />
            <img
              src="/assets/editorial/interlude-field.jpg"
              alt=""
              className="mos-interlude-image"
              width="1600"
              height="900"
              loading="lazy"
              decoding="async"
            />
          </picture>
          <div className="mos-interlude-scrim" />
        </div>

        <div
          className="mos-interlude-content"
          string="parallax[]"
          string-parallax="-0.16"
        >
          <ArrakisRevealHeading
            as="h2"
            id="mos-interlude-title"
            text="One unverified launch claim costs more than the whole campaign."
            className="mos-interlude-headline"
            start="top 86%"
          />
        </div>
      </div>
    </section>
  );
}
