import { useEffect, useRef } from 'react';
import { OrbitalAsciiCore3D } from './OrbitalAsciiCore3D';
import './introOrbitalBand.css';

const DEG = Math.PI / 180;

const TRUST_METRICS = [
  { value: '5', label: 'Isolated specialists' },
  { value: '0', label: 'Cross-agent leakage' },
  { value: '100%', label: 'Source-checked citations' },
];

const CORE_CALLOUTS = [
  {
    index: '01',
    title: 'Shared Grounded Corpus',
    detail: 'Every specialist retrieves strictly from the same curated product specs, brand guidelines, and policy sources.',
  },
  {
    index: '02',
    title: 'Private Specialist Memory',
    detail: 'Brand, PR, Social, Product, and Events reason in isolated memory scopes so one channel never contaminates another.',
  },
  {
    index: '03',
    title: 'Deterministic Citation Guard',
    detail: 'Automated citation verification audits every reference ID and strips unsupported claims before they reach your team.',
  },
  {
    index: '04',
    title: 'Human CMO Review Gate',
    detail: 'High-exposure risk flags pause automatically for explicit sign-off — separate from long-term memory admission.',
  },
];

function clamp01(v) {
  return v < 0 ? 0 : v > 1 ? 1 : v;
}

// Quintic smootherstep E(u) = 6u^5 - 15u^4 + 10u^3 (zero velocity & acceleration at hold boundaries)
function smootherstep(u) {
  const t = clamp01(u);
  return t * t * t * (t * (t * 6 - 15) + 10);
}

function smoothstepRange(edge0, edge1, x) {
  const t = clamp01((x - edge0) / Math.max(1e-5, edge1 - edge0));
  return t * t * (3 - 2 * t);
}

function evalHorizontalX(p) {
  if (p < 0.18) return 0.22;
  if (p < 0.38) return 0.22 - 0.47 * smootherstep((p - 0.18) / 0.20);
  if (p < 0.66) return -0.25;
  if (p < 0.84) return -0.25 + 0.25 * smootherstep((p - 0.66) / 0.18);
  return 0;
}

function evalSeparation(p) {
  if (p < 0.23) return 0;
  if (p < 0.38) return smootherstep((p - 0.23) / 0.15);
  if (p < 0.66) return 1;
  if (p < 0.81) return 1 - smootherstep((p - 0.66) / 0.15);
  return 0;
}

function evalSegment(p, v1, v2, v3) {
  if (p < 0.18) return v1;
  if (p < 0.38) return v1 + (v2 - v1) * smootherstep((p - 0.18) / 0.20);
  if (p < 0.66) return v2;
  if (p < 0.84) return v2 + (v3 - v2) * smootherstep((p - 0.66) / 0.18);
  return v3;
}

/**
 * Screen 4 · 3-Screen Continuous Traveling Orb Chapter (`#introduction`, 450svh)
 * Architecture:
 * - ONE continuously mounted sticky 100svh 3D ASCII Orb stage spanning 3 normal-flow 150svh beats
 *   (pulled up -100svh so Beat 1 starts flush with the wrapper top; zero scroll-hijacking).
 * - Beat 1 (0.00–0.18 hold): Orb assembled on RIGHT (+22vw); technical trust claim + 3 facts on LEFT.
 * - Beat 2 (0.38–0.66 hold): Orb glides LEFT (-22vw) & separates its 3 rings; `01..04` callouts scroll
 *   on RIGHT with physical DOM-derived proximity weights lighting each corresponding ring.
 * - Beat 3 (0.84–1.00 hold): Orb glides CENTER (0vw) & tightly reassembles around our signature
 *   one-liner ("Every claim tested before it ships."), then holds pose as it scrolls cleanly away.
 */
export function IntroOrbitalBand() {
  const storyRef = useRef(null);
  const stageRef = useRef(null);
  const handoffRef = useRef(null);
  const calloutRefs = useRef([]);
  const beatBlockRefs = useRef([]);

  const choreoRef = useRef({
    xFrac: 0.22,
    yFrac: 0,
    separation: 0,
    yaw: -12 * DEG,
    pitch: 6 * DEG,
    scale: 0.94,
    ringWeights: [0, 0, 0],
    rimEmphasis: 0,
    mobile: false,
    snap: true,
  });

  useEffect(() => {
    const story = storyRef.current;
    const stage = stageRef.current;
    if (!story) return undefined;

    const reducedMq = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null;
    let wrapperTop = 0;
    let orbSpanHeight = 1;
    let handoffHeight = 0;
    let lastP = -1;

    function measure() {
      const rect = story.getBoundingClientRect();
      wrapperTop = rect.top + window.scrollY;
      handoffHeight = handoffRef.current ? handoffRef.current.offsetHeight : 0;
      orbSpanHeight = Math.max(1, story.offsetHeight - handoffHeight);
    }

    function sync(forceSnap = false) {
      const vh = Math.max(1, window.innerHeight);
      const vw = Math.max(1, window.innerWidth);
      const isMobile = vw <= 900;
      const isReduced = Boolean(reducedMq?.matches);

      const stickyTravel = Math.max(1, orbSpanHeight - vh);
      const rawScrollIntoStory = window.scrollY - wrapperTop;
      const p = clamp01(rawScrollIntoStory / stickyTravel);
      const bigJump = lastP >= 0 && Math.abs(p - lastP) > 0.35;
      lastP = p;

      const c = choreoRef.current;
      c.mobile = isMobile;

      // Trailing curtain handoff: Orb stays stationary & gently recedes as #platform glides UP over it
      if (stage) {
        if (!isMobile && !isReduced && handoffHeight > 10 && rawScrollIntoStory > stickyTravel) {
          const hp = clamp01((rawScrollIntoStory - stickyTravel) / handoffHeight);
          const easedHp = hp * hp * (3 - 2 * hp);
          stage.style.transform = `scale(${(1 - 0.06 * easedHp).toFixed(4)})`;
          stage.style.opacity = (1 - 0.68 * easedHp).toFixed(3);
        } else {
          stage.style.transform = '';
          stage.style.opacity = '';
        }
      }

      if (isReduced) {
        c.xFrac = isMobile ? 0 : 0.22;
        c.yFrac = isMobile ? -0.22 : 0;
        c.separation = 0;
        c.yaw = 0;
        c.pitch = 0;
        c.scale = isMobile ? 0.68 : 0.94;
        c.ringWeights[0] = 0;
        c.ringWeights[1] = 0;
        c.ringWeights[2] = 0;
        c.rimEmphasis = 0;
        c.snap = true;
      } else {
        const sep = evalSeparation(p);
        c.xFrac = isMobile ? 0 : evalHorizontalX(p);
        c.yFrac = isMobile ? -0.21 : 0;
        c.separation = sep;
        c.yaw = evalSegment(p, -12 * DEG, 18 * DEG, -6 * DEG);
        c.pitch = evalSegment(p, 6 * DEG, -4 * DEG, 0);
        c.scale = isMobile
          ? evalSegment(p, 0.68, 0.62, 0.74)
          : evalSegment(p, 0.94, 0.80, 1.04);
        if (forceSnap || bigJump) {
          c.snap = true;
        }
      }

      // Derive Beat 2 callout emphasis directly from each item's real screen center vs 55% reading line
      const readingY = vh * 0.55;
      for (let i = 0; i < CORE_CALLOUTS.length; i += 1) {
        const el = calloutRefs.current[i];
        if (!el) continue;
        const r = el.getBoundingClientRect();
        const cy = r.top + r.height * 0.5;
        const w = isReduced ? 1 : 1 - smoothstepRange(vh * 0.08, vh * 0.26, Math.abs(cy - readingY));
        el.style.setProperty('--callout-w', w.toFixed(3));
        if (i < 3) {
          c.ringWeights[i] = w;
        } else {
          c.rimEmphasis = w;
        }
      }
    }

    measure();
    sync(true);

    let rafPending = false;
    function scheduleSync() {
      if (rafPending) return;
      rafPending = true;
      window.requestAnimationFrame(() => {
        rafPending = false;
        sync(false);
      });
    }

    function handleResize() {
      measure();
      sync(true);
    }

    const ro = new ResizeObserver(handleResize);
    ro.observe(story);
    window.addEventListener('scroll', scheduleSync, { passive: true });
    window.addEventListener('resize', handleResize, { passive: true });
    reducedMq?.addEventListener?.('change', handleResize);

    // Subtle one-shot entrance fade for Beat 1 & Beat 2 copy blocks (zero continuous text drift)
    const blockObserver = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add('is-revealed');
          }
        });
      },
      { threshold: 0.14 },
    );
    beatBlockRefs.current.forEach((el) => {
      if (el) blockObserver.observe(el);
    });

    return () => {
      ro.disconnect();
      blockObserver.disconnect();
      window.removeEventListener('scroll', scheduleSync);
      window.removeEventListener('resize', handleResize);
      reducedMq?.removeEventListener?.('change', handleResize);
    };
  }, []);

  return (
    <section
      ref={storyRef}
      id="introduction"
      tabIndex={-1}
      className="mos-orb-story"
      data-nav-surface="light"
      aria-labelledby="orb-beat1-title"
    >
      {/* ONE continuously mounted 100svh sticky visual stage backed by the crisp white stipple-edge canvas */}
      <div ref={stageRef} className="mos-orb-stage">
        <div className="mos-orb-bg" aria-hidden="true">
          <picture>
            <source srcSet="/assets/editorial/orb-white-grain.webp" type="image/webp" />
            <img
              src="/assets/editorial/orb-white-grain.jpg"
              alt=""
              className="mos-orb-bg-image"
              width="2400"
              height="1600"
              loading="lazy"
              decoding="async"
            />
          </picture>
        </div>
        <OrbitalAsciiCore3D choreoRef={choreoRef} surface="light" />
      </div>

      {/* 3 normal-flow 150svh reading beats overlapped flush onto the sticky stage */}
      <div className="mos-orb-beats">
        {/* Beat 1 · Left technical trust claim | Orb assembled on Right */}
        <article className="mos-orb-beat mos-orb-beat-left">
          <div className="mos-orb-beat-inner" string="parallax[]" string-parallax="-0.08">
            <div
              ref={(el) => {
                beatBlockRefs.current[0] = el;
              }}
              className="mos-orb-copy-col"
            >
              <p className="mos-orb-kicker">
                <span className="mos-orb-kicker-dot" aria-hidden="true" />
                Grounded Architecture
              </p>
              <h2 id="orb-beat1-title" className="mos-orb-heading">
                Isolated reasoning.
                <br />
                Cited down to the line.
              </h2>
              <p className="mos-orb-lead">
                Every specialist reasons over the same sourced corpus inside its own private memory — and every factual reference is checked programmatically before output reaches your team.
              </p>

              <dl className="mos-orb-metrics" aria-label="Architecture guarantees">
                {TRUST_METRICS.map((item) => (
                  <div key={item.label} className="mos-orb-metric">
                    <dt>{item.value}</dt>
                    <dd>{item.label}</dd>
                  </div>
                ))}
              </dl>
            </div>
          </div>
        </article>

        {/* Beat 2 · Right 01..04 internal engineering breakdown | Orb exploded on Left */}
        <article className="mos-orb-beat mos-orb-beat-right">
          <div className="mos-orb-beat-inner" string="parallax[]" string-parallax="-0.08">
            <div
              ref={(el) => {
                beatBlockRefs.current[1] = el;
              }}
              className="mos-orb-copy-col"
            >
              <p className="mos-orb-kicker">
                <span className="mos-orb-kicker-dot" aria-hidden="true" />
                Inside the Engine
              </p>
              <h2 className="mos-orb-heading">
                Verified from
                <br />
                the core out.
              </h2>

              <ol className="mos-orb-callouts">
                {CORE_CALLOUTS.map((item, idx) => (
                  <li
                    key={item.index}
                    ref={(el) => {
                      calloutRefs.current[idx] = el;
                    }}
                    className="mos-orb-callout"
                  >
                    <span className="mos-orb-callout-num">{item.index}</span>
                    <div className="mos-orb-callout-body">
                      <h3>{item.title}</h3>
                      <p>{item.detail}</p>
                    </div>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        </article>

        {/* Beat 3 · Resolution: Orb tightly reassembled dead-center around our signature one-liner */}
        <article className="mos-orb-beat mos-orb-beat-center">
          <div className="mos-orb-beat-inner">
            <div
              ref={(el) => {
                beatBlockRefs.current[2] = el;
              }}
              className="mos-orb-center-copy"
            >
              <h2 className="mos-orb-resolution">
                Every claim tested before it ships.
              </h2>
            </div>
          </div>
        </article>

        {/* Trailing 100svh sticky handoff tail so #platform glides cleanly UP over the stationary centered Orb */}
        <div ref={handoffRef} className="mos-orb-handoff" aria-hidden="true" />
      </div>
    </section>
  );
}
