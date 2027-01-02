import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { ArrowUpRight, X } from 'lucide-react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { useMediaQuery } from '../../lib/useMediaQuery';
import { jumpScrollTo, smoothScrollTo } from '../../lib/useHomepageScroll';
import { ArrakisRevealHeading } from './ArrakisRevealHeading';
import { PLATFORM_LAYERS } from './platformLayers';
import './assayIsometricStack.css';

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  gsap.registerPlugin(ScrollTrigger);
}

// Full-scale Arrakis-proportion monument floating with crisp 28px air gaps between consecutive 36px slabs
const VIEW_CX = 350;
const STACK_Y = [430, 366, 302, 238, 174];
const SETTLE_LIFT = 46;

// Monotonic bottom-to-top stacking schedule tuned for silky Lenis inertial glide
const DOCK_STARTS = [-1, 0.1, 0.27, 0.44, 0.61];
const DOCK_DUR = 0.15;
const SPOTLIGHT_PROGRESS = [0.04, 0.25, 0.42, 0.59, 0.76];
const AUTO_WAYPOINTS = [0.04, 0.25, 0.42, 0.59, 0.76, 0.94];
const IDLE_DELAY_MS = 2000;
const RAIL_ORDER = [4, 3, 2, 1, 0];

const HIT_HEX_POINTS = '0,-118 218,0 218,36 0,154 -218,36 -218,0';
const HIT_BEVEL_POINTS = '-218,0 0,118 218,0 218,36 0,154 -218,36';
const ISO_PLANE_MATRIX = 'matrix(0.84, 0.455, -0.84, 0.455, 0, 0)';

function clamp01(value) {
  return Math.max(0, Math.min(1, value));
}

function smooth(value) {
  const t = clamp01(value);
  return t * t * (3 - 2 * t);
}

function evaluateStackScroll(rawProgress) {
  const p = clamp01(rawProgress);
  const dockedRaw = new Array(5);
  const docked = new Array(5);
  const yOffsets = new Array(5);
  const solidOpacities = new Array(5);
  const deckOpacities = new Array(5);
  const spotlightOpacities = new Array(5);

  for (let i = 0; i < 5; i += 1) {
    const raw = i === 0 ? 1 : clamp01((p - DOCK_STARTS[i]) / DOCK_DUR);
    dockedRaw[i] = raw;
    docked[i] = smooth(raw);
  }

  const medRaw = clamp01((p - 0.8) / 0.14);
  const medallionOpacity = smooth((medRaw - 0.35) / 0.65);

  for (let i = 0; i < 5; i += 1) {
    const raw = dockedRaw[i];
    const d = docked[i];
    const nextRaw = i < 4 ? dockedRaw[i + 1] : medRaw;
    const solidProgress = i === 0 ? 1 : smooth(raw / 0.72);
    const outFade = 1 - smooth(nextRaw / 0.48);
    const inFade = i === 0 ? 1 : smooth((raw - 0.35) / 0.65);

    yOffsets[i] = STACK_Y[i] - SETTLE_LIFT * (1 - d);
    solidOpacities[i] = solidProgress;
    deckOpacities[i] = inFade * outFade;
    spotlightOpacities[i] = i === 4 ? solidProgress : solidProgress * (1 - smooth(nextRaw) * 0.88);
  }

  let activeIdx = 0;
  for (let i = 1; i < 5; i += 1) {
    if (p >= DOCK_STARTS[i] + DOCK_DUR * 0.45) {
      activeIdx = i;
    }
  }

  const unified = p >= 0.87;
  const uiKey = unified ? 'unified' : `layer-${activeIdx}`;

  return {
    yOffsets,
    solidOpacities,
    deckOpacities,
    spotlightOpacities,
    medallionOpacity,
    activeIdx: unified ? -1 : activeIdx,
    topDockedIdx: activeIdx,
    unified,
    uiKey,
  };
}

/** Shared minimal sleek header strip + glass shimmer clip inside [-112..112] */
function DeckChrome({ title, pill, accentPill = false, clipId, shimmerId }) {
  return (
    <>
      <rect
        x="-114"
        y="-114"
        width="228"
        height="228"
        fill="rgba(12, 13, 20, 0.36)"
        stroke="rgba(244, 243, 239, 0.22)"
        strokeWidth="1"
      />
      {/* Perimeter hairline light tracer */}
      <rect
        x="-114"
        y="-114"
        width="228"
        height="228"
        fill="none"
        stroke="rgba(244, 243, 239, 0.72)"
        strokeWidth="1.2"
        strokeDasharray="64 848"
        className="mos-beam-perimeter"
      />
      {/* Diagonal glass specular shimmer */}
      <g clipPath={`url(#${clipId})`}>
        <rect
          x="-240"
          y="-160"
          width="110"
          height="320"
          fill={`url(#${shimmerId})`}
          className="mos-glass-shimmer"
        />
      </g>
      {/* Compact minimal top header bar */}
      <circle cx="-98" cy="-94" r="2.8" fill={accentPill ? '#ff5a37' : '#f4f3ef'} className="mos-node-breathe" />
      <text x="-88" y="-90" className="mos-deck-title">{title}</text>
      <rect
        x="42"
        y="-103"
        width="62"
        height="18"
        rx="2"
        fill={accentPill ? 'rgba(255,90,55,0.12)' : 'rgba(244,243,239,0.06)'}
        stroke={accentPill ? 'rgba(255,90,55,0.62)' : 'rgba(244,243,239,0.3)'}
        strokeWidth="0.9"
      />
      <text x="73" y="-91" textAnchor="middle" className={`mos-deck-pill${accentPill ? ' is-accent' : ''}`}>
        {pill}
      </text>
      <line x1="-108" y1="-76" x2="108" y2="-76" stroke="rgba(244, 243, 239, 0.16)" strokeWidth="1" />
    </>
  );
}

const DECK_META = {
  branding: {
    title: 'Branding Agent',
    pill: 'ISOLATED',
    accent: false,
    stat: '2',
    statSub: 'cited sources locked',
    cta: 'Inspect',
    footLine1: 'Positioning anchored to [SRC-01] & [SRC-02]',
    footLine2: 'inside private brand memory scope.',
  },
  pr: {
    title: 'PR & Policy Agent',
    pill: 'GATED',
    accent: true,
    stat: '1',
    statSub: 'claim held for review',
    cta: 'Review',
    footLine1: 'Action Required: FTC §260.4 environmental',
    footLine2: 'claim flagged for explicit CMO sign-off.',
  },
  social: {
    title: 'Social Agent',
    pill: 'GROUNDED',
    accent: false,
    stat: '3',
    statSub: 'prep steps verified',
    cta: 'Inspect',
    footLine1: 'Trade-in backup checklist grounded in',
    footLine2: 'real customer questions — zero hype.',
  },
  product_marketing: {
    title: 'Product Agent',
    pill: 'AUDITED',
    accent: false,
    stat: '1',
    statSub: 'unverified claim cut',
    cta: 'Inspect',
    footLine1: '90-day repair terms and confirmed',
    footLine2: 'condition tiers verified against corpus.',
  },
  events: {
    title: 'Field Events Agent',
    pill: 'SCOPED',
    accent: false,
    stat: '3',
    statSub: 'clinic tracks planned',
    cta: 'Inspect',
    footLine1: 'Local device-care agenda bounded to',
    footLine2: 'explicit venue and budget constraints.',
  },
};

function SpecialistDeck({ layerId, deckRef, clipId, shimmerId }) {
  const meta = DECK_META[layerId] || DECK_META.branding;
  return (
    <g ref={deckRef} className="mos-iso-deck-plane" aria-hidden="true">
      <g transform={ISO_PLANE_MATRIX}>
        <DeckChrome
          title={meta.title}
          pill={meta.pill}
          accentPill={meta.accent}
          clipId={clipId}
          shimmerId={shimmerId}
        />

        {/* Arrakis-style crisp operational telemetry directly on the slab face */}
        <text x="-94" y="-22" className="mos-deck-stat">
          {meta.stat}
        </text>
        <text x="-94" y="-2" className="mos-deck-stat-sub">
          {meta.statSub}
        </text>

        {/* Rounded Inspect / Review action pill */}
        <rect
          x="-94"
          y="14"
          width="68"
          height="24"
          rx="4"
          fill={meta.accent ? 'rgba(255, 90, 55, 0.14)' : 'rgba(244, 243, 239, 0.06)'}
          stroke={meta.accent ? 'rgba(255, 90, 55, 0.72)' : 'rgba(244, 243, 239, 0.56)'}
          strokeWidth="1"
        />
        <text x="-60" y="30" textAnchor="middle" className="mos-deck-cta-label">
          {meta.cta}
        </text>

        {/* Bottom hairline divider + real Assay action/status footer */}
        <line x1="-106" y1="62" x2="106" y2="62" stroke="rgba(244, 243, 239, 0.16)" strokeWidth="1" />
        <polygon
          points="-94,76 -88,82 -94,88 -100,82"
          fill="none"
          stroke={meta.accent ? '#ff5a37' : 'rgba(244, 243, 239, 0.56)'}
          strokeWidth="1"
        />
        <text x="-80" y="81" className="mos-deck-foot-line">
          {meta.footLine1}
        </text>
        <text x="-80" y="96" className="mos-deck-foot-line is-dim">
          {meta.footLine2}
        </text>
      </g>
    </g>
  );
}

/** Final Full-Stack Crown Medallion — 8 orbital nodes streaming inward into the luminous Assay core */
function UnifiedCrownMedallion({ medallionRef, beamBoneId }) {
  const nodes = [0, 45, 90, 135, 180, 225, 270, 315];

  return (
    <g ref={medallionRef} className="mos-plate-medallion" aria-hidden="true">
      <g transform={ISO_PLANE_MATRIX}>
        <rect
          x="-114"
          y="-114"
          width="228"
          height="228"
          fill="rgba(12, 13, 19, 0.22)"
          stroke="rgba(244, 243, 239, 0.28)"
          strokeWidth="1.1"
        />
        <rect
          x="-104"
          y="-104"
          width="208"
          height="208"
          fill="none"
          stroke="rgba(244, 243, 239, 0.14)"
          strokeWidth="1"
        />

        {/* Rotating geometric orbital lattice with inward radial light pulses */}
        <g className="mos-anim-medallion-orbit">
          <circle cx="0" cy="0" r="92" fill="transparent" />
          <circle
            cx="0"
            cy="0"
            r="80"
            fill="none"
            stroke="rgba(244, 243, 239, 0.36)"
            strokeWidth="1.2"
            strokeDasharray="5 6"
          />
          <circle cx="0" cy="0" r="56" fill="none" stroke="rgba(244, 243, 239, 0.18)" strokeWidth="1" />
          {nodes.map((deg, idx) => {
            const rad = (deg * Math.PI) / 180;
            const xOuter = Math.cos(rad) * 80;
            const yOuter = Math.sin(rad) * 80;
            const xInner = Math.cos(rad) * 36;
            const yInner = Math.sin(rad) * 36;
            return (
              <g key={deg}>
                <line
                  x1={xOuter.toFixed(1)}
                  y1={yOuter.toFixed(1)}
                  x2={xInner.toFixed(1)}
                  y2={yInner.toFixed(1)}
                  stroke="rgba(244, 243, 239, 0.22)"
                  strokeWidth="1.1"
                />
                <path
                  d={`M${xOuter.toFixed(1)},${yOuter.toFixed(1)} L${xInner.toFixed(1)},${yInner.toFixed(1)}`}
                  fill="none"
                  stroke={deg === 0 ? '#ff5a37' : `url(#${beamBoneId})`}
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeDasharray="16 64"
                  className={`mos-radial-pulse mos-radial-d${idx % 4}`}
                />
                <circle
                  cx={xOuter.toFixed(1)}
                  cy={yOuter.toFixed(1)}
                  r={deg % 90 === 0 ? '6.5' : '4.5'}
                  fill="#151720"
                  stroke={deg === 0 ? '#ff5a37' : '#e8e6de'}
                  strokeWidth="1.3"
                />
                <circle
                  cx={xOuter.toFixed(1)}
                  cy={yOuter.toFixed(1)}
                  r="1.8"
                  fill={deg === 0 ? '#ff5a37' : '#f4f3ef'}
                />
              </g>
            );
          })}
        </g>

        {/* Center luminous bone Assay emblem tile */}
        <rect
          x="-34"
          y="-34"
          width="68"
          height="68"
          rx="5"
          fill="#eeece4"
          stroke="#f4f3ef"
          strokeWidth="1.2"
        />
        <circle cx="0" cy="0" r="20" fill="none" stroke="#111218" strokeWidth="1.6" />
        <ellipse cx="0" cy="0" rx="10" ry="20" fill="none" stroke="#111218" strokeWidth="1.3" />
        <line x1="-20" y1="0" x2="20" y2="0" stroke="#111218" strokeWidth="1.3" />
        <circle cx="0" cy="0" r="3.4" fill="#ff5a37" />
      </g>
    </g>
  );
}

/**
 * Screen 5 · Part A: Pinned 5-Layer Isometric Monument (`#platform`).
 * Full-viewport Arrakis monument with sleek gradient beam animations per specialist
 * layer and zero hidden text selection leaks.
 */
export function AssayIsometricStack({ onSelectLayer }) {
  const uid = useId().replace(/:/g, '');
  const shadowId = `mosSlabShadow-${uid}`;
  const topActiveId = `mosSlabTopActive-${uid}`;
  const topIdleId = `mosSlabTopIdle-${uid}`;
  const clipId = `mosDeckClip-${uid}`;
  const shimmerId = `mosShimmer-${uid}`;
  const beamBoneId = `mosBeamBone-${uid}`;

  const staticMode = useMediaQuery('(prefers-reduced-motion: reduce), (max-height: 620px)');
  const runwayRef = useRef(null);
  const triggerRef = useRef(null);
  const cancelAutoRef = useRef(null);

  const slabRefs = useRef([]);
  const solidRefs = useRef([]);
  const deckRefs = useRef([]);
  const spotlightRefs = useRef([]);
  const medallionRef = useRef(null);

  const [staticLayerIdx, setStaticLayerIdx] = useState(-1);
  const [openAgentId, setOpenAgentId] = useState(null);
  const openAgent = openAgentId
    ? PLATFORM_LAYERS.find((item) => item.id === openAgentId) || null
    : null;

  useEffect(() => {
    if (!openAgentId) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') setOpenAgentId(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [openAgentId]);
  const beatUiKeyRef = useRef('layer-0');
  const [beatUi, setBeatUi] = useState({
    key: 'layer-0',
    activeIdx: 0,
    topDockedIdx: 0,
    unified: false,
  });

  useLayoutEffect(() => {
    const runway = runwayRef.current;
    if (!runway) return undefined;

    const applyProgress = (rawProgress) => {
      const state = evaluateStackScroll(rawProgress);

      for (let i = 0; i < 5; i += 1) {
        const slabEl = slabRefs.current[i];
        if (slabEl) {
          slabEl.style.transform = `translate3d(${VIEW_CX}px, ${state.yOffsets[i].toFixed(2)}px, 0)`;
          slabEl.style.pointerEvents = state.solidOpacities[i] < 0.5 ? 'none' : 'auto';
          slabEl.style.visibility = state.solidOpacities[i] > 0.005 ? 'visible' : 'hidden';
        }
        if (solidRefs.current[i]) {
          solidRefs.current[i].style.opacity = state.solidOpacities[i].toFixed(3);
        }
        const deckEl = deckRefs.current[i];
        if (deckEl) {
          const op = state.deckOpacities[i];
          deckEl.style.opacity = op.toFixed(3);
          deckEl.style.visibility = op > 0.01 ? 'visible' : 'hidden';
          deckEl.dataset.deckLive = op > 0.35 ? 'true' : 'false';
        }
        if (spotlightRefs.current[i]) {
          spotlightRefs.current[i].style.opacity = state.spotlightOpacities[i].toFixed(3);
        }
      }

      if (medallionRef.current) {
        const mOp = state.medallionOpacity;
        medallionRef.current.style.opacity = mOp.toFixed(3);
        medallionRef.current.style.visibility = mOp > 0.01 ? 'visible' : 'hidden';
        medallionRef.current.dataset.medallionLive = mOp > 0.05 ? 'true' : 'false';
      }

      if (state.uiKey !== beatUiKeyRef.current) {
        beatUiKeyRef.current = state.uiKey;
        setBeatUi({
          key: state.uiKey,
          activeIdx: state.activeIdx,
          topDockedIdx: state.topDockedIdx,
          unified: state.unified,
        });
      }
    };

    if (staticMode) {
      applyProgress(staticLayerIdx >= 0 ? SPOTLIGHT_PROGRESS[staticLayerIdx] : 1);
      return undefined;
    }

    // Hybrid Lenis-Synced Scroll + Idle Auto-Showcase (single lockstep gsap.ticker loop):
    // - Runs directly on gsap.ticker right after prioritized Lenis updates ScrollTrigger.
    // - When parked inside the pinned stage and idle for >= 2.0s, layers ease smoothly bottom-to-top
    //   and HOLD at the assembled Crown (never unloading in a loop).
    // - When the user scrolls down after auto-showcase advanced ahead of scrollProgress, the hidden
    //   sticky runway silently syncs forward so scrolling goes straight to the next screen (or next
    //   remaining slab) with ZERO unloading and ZERO visual jump.
    let scrollProgress = 0;
    let displayProgress = 0;
    let lastApplied = -1;
    let lastScrollAt = performance.now();
    let isPinnedActive = false;
    let isAutoPlaying = false;
    let autoAdvanced = false;
    let autoCompleted = false;
    let isSyncingForward = false;
    let autoHoldUntil = 0;
    let autoWaypointIdx = 0;
    let tickerAttached = false;
    let disposed = false;

    const findNextWaypointIndex = (p) => {
      for (let i = 0; i < AUTO_WAYPOINTS.length; i += 1) {
        if (AUTO_WAYPOINTS[i] > p + 0.02) return i;
      }
      return AUTO_WAYPOINTS.length - 1;
    };

    const tick = (_time, deltaTimeMs) => {
      if (disposed || !isPinnedActive) return;
      const now = performance.now();
      const dt = Math.min(0.05, Math.max(0.001, (deltaTimeMs || 16.67) / 1000));
      const idleMs = now - lastScrollAt;

      if (idleMs < IDLE_DELAY_MS) {
        isAutoPlaying = false;
        // If auto-showcase already built the stack and user is exiting upward out of top, hold steady (no flash-unload)
        if (autoAdvanced && scrollProgress <= 0.12 && displayProgress > scrollProgress + 0.05) {
          // intentionally hold displayProgress
        } else {
          // Silky exponential damping chasing live Lenis scrollProgress (zero deadband)
          const diff = scrollProgress - displayProgress;
          if (Math.abs(diff) < 0.0002) {
            displayProgress = scrollProgress;
          } else {
            displayProgress += diff * (1 - Math.exp(-dt / 0.095));
          }
        }
      } else if (!autoCompleted) {
        // Stationary visitor parked on the pinned stack: gently ease tier by tier, then hold at full Crown
        if (!isAutoPlaying) {
          isAutoPlaying = true;
          autoWaypointIdx = findNextWaypointIndex(displayProgress);
          autoHoldUntil = now + 220;
        }

        if (now >= autoHoldUntil) {
          const finalIdx = AUTO_WAYPOINTS.length - 1;
          const targetP = AUTO_WAYPOINTS[autoWaypointIdx];
          const diff = targetP - displayProgress;
          const maxStep = dt * 0.175;
          const rawStep = diff * (1 - Math.exp(-dt * 2.5));
          const clampedStep = Math.max(-maxStep, Math.min(maxStep, rawStep));
          displayProgress += clampedStep;
          if (displayProgress > scrollProgress + 0.015) {
            autoAdvanced = true;
          }
          if (Math.abs(targetP - displayProgress) <= 0.002) {
            displayProgress = targetP;
            if (autoWaypointIdx >= finalIdx) {
              autoCompleted = true;
              isAutoPlaying = false;
            } else {
              autoHoldUntil = now + 1100;
              autoWaypointIdx += 1;
            }
          }
        }
      }

      if (Math.abs(displayProgress - lastApplied) >= 0.00008) {
        lastApplied = displayProgress;
        applyProgress(displayProgress);
      }
    };

    const attachTicker = () => {
      if (!tickerAttached && !disposed && isPinnedActive) {
        tickerAttached = true;
        gsap.ticker.add(tick);
      }
    };

    const detachTicker = () => {
      if (tickerAttached) {
        tickerAttached = false;
        gsap.ticker.remove(tick);
      }
    };

    const trigger = ScrollTrigger.create({
      trigger: runway,
      start: 'top top',
      end: 'bottom bottom',
      scrub: true,
      onToggle: (self) => {
        isPinnedActive = self.isActive;
        if (isPinnedActive) {
          lastScrollAt = performance.now();
          attachTicker();
        } else {
          isAutoPlaying = false;
          scrollProgress = self.progress;
          if (self.progress >= 0.99) {
            autoAdvanced = false;
            autoCompleted = false;
            displayProgress = 1;
            lastApplied = 1;
            applyProgress(1);
          } else if (self.progress <= 0.01 && !autoAdvanced) {
            displayProgress = 0;
            lastApplied = 0;
            applyProgress(0);
          }
          detachTicker();
        }
      },
      onUpdate: (self) => {
        if (isSyncingForward) {
          scrollProgress = self.progress;
          return;
        }
        const prevP = scrollProgress;
        const nextP = self.progress;
        const delta = nextP - prevP;
        scrollProgress = nextP;
        if (Math.abs(delta) > 0.00015) {
          lastScrollAt = performance.now();
        }

        if (autoAdvanced && displayProgress > nextP + 0.025) {
          if (delta > 0.0004) {
            // Downward scroll after auto-showcase advanced: never unload!
            isSyncingForward = true;
            isAutoPlaying = false;
            autoAdvanced = false;
            autoCompleted = false;
            if (displayProgress >= 0.76) {
              // All 5 slabs already stacked -> silently align runway to exit & glide straight to next screen
              displayProgress = Math.max(displayProgress, 0.94);
              lastApplied = displayProgress;
              applyProgress(displayProgress);
              scrollProgress = 1;
              jumpScrollTo(self.end);
              const exitY = Math.round(self.end + Math.max(window.innerHeight - 96, 520));
              smoothScrollTo(exitY, { duration: 0.9 });
            } else {
              // Partial auto-play -> silently align runway to current slab and carry downward momentum forward
              const syncY = self.start + (self.end - self.start) * displayProgress;
              scrollProgress = displayProgress;
              jumpScrollTo(syncY);
              smoothScrollTo(Math.min(self.end, syncY + 240), { duration: 0.45 });
            }
            isSyncingForward = false;
          } else if (delta < -0.0004 && prevP > 0.12) {
            // Mid-runway intentional upward scroll -> align to visible slab so user peels layers smoothly
            isSyncingForward = true;
            isAutoPlaying = false;
            autoAdvanced = false;
            autoCompleted = false;
            const syncY = self.start + (self.end - self.start) * displayProgress;
            scrollProgress = displayProgress;
            jumpScrollTo(syncY);
            isSyncingForward = false;
          }
        }
      },
      onRefresh: (self) => {
        scrollProgress = self.progress;
        isPinnedActive = self.isActive;
        if (!isAutoPlaying && !autoAdvanced) {
          displayProgress = self.progress;
          lastApplied = self.progress;
          applyProgress(self.progress);
        }
        if (isPinnedActive) attachTicker();
        else detachTicker();
      },
    });

    // Clean off-screen reset when user scrolls completely back above #agents-stack (zero visible flash)
    const resetTrigger = ScrollTrigger.create({
      trigger: runway,
      start: 'top bottom',
      onLeaveBack: () => {
        isAutoPlaying = false;
        autoAdvanced = false;
        autoCompleted = false;
        scrollProgress = 0;
        displayProgress = 0;
        lastApplied = 0;
        applyProgress(0);
      },
    });

    triggerRef.current = trigger;
    cancelAutoRef.current = () => {
      isAutoPlaying = false;
      autoAdvanced = false;
      autoCompleted = false;
      lastScrollAt = performance.now();
    };
    scrollProgress = trigger.progress;
    displayProgress = trigger.progress;
    lastApplied = trigger.progress;
    isPinnedActive = trigger.isActive;
    applyProgress(trigger.progress);
    if (isPinnedActive) attachTicker();

    return () => {
      disposed = true;
      detachTicker();
      cancelAutoRef.current = null;
      triggerRef.current = null;
      resetTrigger.kill();
      trigger.kill();
    };
  }, [staticMode, staticLayerIdx]);

  const handleSelectLayer = (layerId, idx) => {
    onSelectLayer?.(layerId);
    setOpenAgentId((prev) => (prev === layerId ? null : layerId));
    if (staticMode) {
      setStaticLayerIdx((prev) => (prev === idx ? -1 : idx));
      return;
    }

    const runway = runwayRef.current;
    const st = triggerRef.current;
    const targetP = SPOTLIGHT_PROGRESS[idx];
    cancelAutoRef.current?.();

    let targetY = 0;
    if (st) {
      targetY = st.start + (st.end - st.start) * targetP;
    } else if (runway) {
      const top = window.scrollY + runway.getBoundingClientRect().top;
      const travel = Math.max(1, runway.offsetHeight - window.innerHeight);
      targetY = top + travel * targetP;
    } else {
      return;
    }

    smoothScrollTo(targetY, { duration: 1.05 });
  };

  return (
    <div id="agents-stack" tabIndex={-1} className="mos-iso-section">
      <div className="mos-iso-header">
        <ArrakisRevealHeading
          as="h2"
          id="platform-title"
          text="Five isolated layers over one shared corpus"
          className="mos-iso-title"
          stagger={0.014}
          duration={0.48}
        />
      </div>

      <div ref={runwayRef} className="mos-iso-runway">
        <div className="mos-iso-viewport">
          <div className="mos-iso-grid">
            {/* Left Inner-Bracket Index Mirror: top 05 down to bottom 01 */}
            <div className="mos-iso-rail mos-iso-rail-left" aria-hidden="true">
              <div className="mos-iso-rail-items">
                {RAIL_ORDER.map((idx) => {
                  const layer = PLATFORM_LAYERS[idx];
                  const isSpotlight = idx === beatUi.activeIdx;
                  const isUnified = beatUi.unified;
                  const isDocked = !beatUi.unified && idx < beatUi.topDockedIdx;
                  const classes = [
                    'mos-iso-index-btn',
                    isSpotlight ? 'is-active' : '',
                    isUnified ? 'is-unified' : '',
                    isDocked ? 'is-docked' : '',
                  ]
                    .filter(Boolean)
                    .join(' ');

                  return (
                    <button
                      key={layer.id}
                      type="button"
                      tabIndex={-1}
                      data-scroll-interrupt="true"
                      className={classes}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => handleSelectLayer(layer.id, idx)}
                    >
                      <svg className="mos-iso-mini-diamond" viewBox="0 0 30 18" aria-hidden="true">
                        <polygon
                          points="15,2 28,9 15,16 2,9"
                          fill={
                            isSpotlight || isUnified
                              ? 'rgba(244, 243, 239, 0.16)'
                              : isDocked
                                ? 'rgba(244, 243, 239, 0.06)'
                                : 'none'
                          }
                          stroke={
                            isSpotlight || isUnified
                              ? '#f4f3ef'
                              : isDocked
                                ? 'rgba(244, 243, 239, 0.48)'
                                : 'rgba(244, 243, 239, 0.28)'
                          }
                          strokeWidth={isSpotlight ? '1.45' : '1'}
                        />
                      </svg>
                      <span className="mos-iso-index-num">{layer.index}</span>
                    </button>
                  );
                })}
              </div>
              <span className="mos-iso-rail-bracket mos-iso-rail-bracket-inner-r" aria-hidden="true" />
            </div>

            {/* Center Full-Scale Pinned 5-Layer Isometric Monument */}
            <div className="mos-iso-stage">
              <span className="mos-iso-corner mos-iso-corner-tl" aria-hidden="true" />
              <span className="mos-iso-corner mos-iso-corner-tr" aria-hidden="true" />
              <span className="mos-iso-corner mos-iso-corner-bl" aria-hidden="true" />
              <span className="mos-iso-corner mos-iso-corner-br" aria-hidden="true" />

              <svg
                className="mos-iso-svg"
                viewBox="0 0 700 660"
                preserveAspectRatio="xMidYMid meet"
                aria-hidden="true"
                focusable="false"
              >
                <defs>
                  <radialGradient id={shadowId} cx="50%" cy="50%" r="50%">
                    <stop offset="0%" stopColor="rgba(0, 0, 0, 0.78)" />
                    <stop offset="56%" stopColor="rgba(0, 0, 0, 0.34)" />
                    <stop offset="100%" stopColor="rgba(0, 0, 0, 0)" />
                  </radialGradient>
                  <linearGradient id={topActiveId} x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stopColor="#262830" />
                    <stop offset="52%" stopColor="#18191f" />
                    <stop offset="100%" stopColor="#111216" />
                  </linearGradient>
                  <linearGradient id={topIdleId} x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stopColor="#1e1f26" />
                    <stop offset="100%" stopColor="#111216" />
                  </linearGradient>
                  <linearGradient id={shimmerId} x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="rgba(244, 243, 239, 0)" />
                    <stop offset="50%" stopColor="rgba(244, 243, 239, 0.08)" />
                    <stop offset="100%" stopColor="rgba(244, 243, 239, 0)" />
                  </linearGradient>
                  <linearGradient id={beamBoneId} x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="rgba(244, 243, 239, 0.15)" />
                    <stop offset="50%" stopColor="#f4f3ef" />
                    <stop offset="100%" stopColor="rgba(244, 243, 239, 0.25)" />
                  </linearGradient>
                  <clipPath id={clipId}>
                    <rect x="-114" y="-114" width="228" height="228" />
                  </clipPath>
                </defs>

                {/* Detached floating ground shadow hovering below Slab 01 so the stack reads airborne on pure #09090b grain */}
                <g className="mos-iso-ground-shadow-wrap" transform="translate(350, 626)">
                  <ellipse cx="0" cy="0" rx="194" ry="26" fill={`url(#${shadowId})`} className="mos-iso-ground-shadow" />
                </g>

                <g className="mos-iso-levitate">
                  {PLATFORM_LAYERS.map((layer, idx) => {
                    const isTopVisible = idx === beatUi.topDockedIdx;
                    return (
                      <g
                        key={layer.id}
                        ref={(el) => {
                          slabRefs.current[idx] = el;
                        }}
                        data-scroll-interrupt="true"
                        className="mos-iso-slab"
                        onClick={() => handleSelectLayer(layer.id, idx)}
                      >
                        <polygon
                          points={isTopVisible ? HIT_HEX_POINTS : HIT_BEVEL_POINTS}
                          fill="transparent"
                          className="mos-iso-plate-hit"
                        />

                        {/* Solid 36px-Walled 3D Obsidian Slab leaving crisp 28px air gap between consecutive layers */}
                        <g
                          ref={(el) => {
                            solidRefs.current[idx] = el;
                          }}
                          className="mos-iso-solid"
                        >
                          <ellipse cx="0" cy="82" rx="212" ry="78" fill={`url(#${shadowId})`} />
                          <polygon points="-218,0 0,118 0,154 -218,36" className="mos-iso-side-left" />
                          <polygon points="218,0 0,118 0,154 218,36" className="mos-iso-side-right" />
                          <line x1="0" y1="118" x2="0" y2="154" className="mos-iso-side-seam" />
                          <polygon
                            points="0,-118 218,0 0,118 -218,0"
                            className="mos-iso-top-face"
                            fill={`url(#${topIdleId})`}
                          />
                          <polygon
                            ref={(el) => {
                              spotlightRefs.current[idx] = el;
                            }}
                            points="0,-118 218,0 0,118 -218,0"
                            className="mos-iso-top-spotlight"
                            fill={`url(#${topActiveId})`}
                          />
                          <polygon
                            points="0,-105 194,0 0,105 -194,0"
                            fill="none"
                            className="mos-iso-deck-line"
                          />
                        </g>

                        {/* Crisp Arrakis-Style Operational Agent Deck */}
                        <SpecialistDeck
                          layerId={layer.id}
                          deckRef={(el) => {
                            deckRefs.current[idx] = el;
                          }}
                          clipId={clipId}
                          shimmerId={shimmerId}
                        />

                        {/* Unified Assay Orbital Medallion (locks onto crown slab at full stack) */}
                        {idx === 4 && <UnifiedCrownMedallion medallionRef={medallionRef} beamBoneId={beamBoneId} />}
                      </g>
                    );
                  })}
                </g>
              </svg>

              {/* Minimal click-to-open Agent Detail Panel (zero carousel photos, dismissible via X or Escape) */}
              {openAgent && (
                <aside
                  className="mos-iso-drawer"
                  role="dialog"
                  aria-label={`${openAgent.label} details`}
                >
                  <div className="mos-iso-drawer-head">
                    <span className="mos-iso-drawer-meta">
                      {openAgent.index} · {openAgent.label}
                    </span>
                    <button
                      type="button"
                      className="mos-iso-drawer-close"
                      onClick={() => setOpenAgentId(null)}
                      aria-label="Close agent details"
                    >
                      <X size={15} aria-hidden="true" />
                    </button>
                  </div>
                  <h3 className="mos-iso-drawer-title">{openAgent.headline}</h3>
                  <p className="mos-iso-drawer-body">{openAgent.walkthroughCopy}</p>
                  <div className="mos-iso-drawer-foot">
                    <span className="mos-iso-drawer-anchor">{openAgent.sourceAnchor}</span>
                    <a className="mos-iso-drawer-link" href="/console">
                      <span>Open in Console</span>
                      <ArrowUpRight size={14} aria-hidden="true" />
                    </a>
                  </div>
                </aside>
              )}
            </div>

            {/* Right Inner-Bracket Rail: authoritative accessible control group */}
            <div className="mos-iso-rail mos-iso-rail-right">
              <span className="mos-iso-rail-bracket mos-iso-rail-bracket-inner-l" aria-hidden="true" />
              <div className="mos-iso-rail-names" role="group" aria-label="Jump to specialist layer">
                {RAIL_ORDER.map((idx) => {
                  const layer = PLATFORM_LAYERS[idx];
                  const isSpotlight = idx === beatUi.activeIdx;
                  const isUnified = beatUi.unified;
                  const isDocked = !beatUi.unified && idx < beatUi.topDockedIdx;
                  const classes = [
                    'mos-iso-name-btn',
                    isSpotlight ? 'is-active' : '',
                    isUnified ? 'is-unified' : '',
                    isDocked ? 'is-docked' : '',
                  ]
                    .filter(Boolean)
                    .join(' ');

                  return (
                    <button
                      key={layer.id}
                      type="button"
                      aria-pressed={isSpotlight}
                      data-scroll-interrupt="true"
                      className={classes}
                      onClick={() => handleSelectLayer(layer.id, idx)}
                    >
                      <span className="mos-iso-name-dot" aria-hidden="true" />
                      <span>{layer.shortLabel}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
