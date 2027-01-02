import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { Plus } from 'lucide-react';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { DomSwarmOverlay } from './DomSwarmOverlay';
import { SwarmBuildStage } from './SwarmAuthoringBuilds';
import './recordedRunProof.css';

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  gsap.registerPlugin(ScrollTrigger);
}

const ALL_LANES = [
  { id: 'branding', label: 'Branding' },
  { id: 'pr', label: 'PR & Policy' },
  { id: 'product_marketing', label: 'Product' },
  { id: 'social', label: 'Social' },
  { id: 'events', label: 'Field Events' },
  { id: 'triage', label: 'Triage' },
];

const DISSOLVE_MS = 480;
const TRIGGER_SPRING = { type: 'spring', stiffness: 420, damping: 24 };

function getPrefersReducedMotion() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Full-Screen `100vw × 100svh` Results Section inside `#threshold-results-runway`.
 * - Synchronized in-place swap from shrunk blurry `#problem` card → zooms forward edge-to-edge
 * - 100% manual user-controlled agent picker (ZERO auto-building, ZERO handoff prompt)
 * - Deliberate 60-cursor (3 × 20) swarm builds ONLY the lane the user clicks
 */
export function RecordedRunProof({ catalog: _catalog, onOpenConsole: _onOpenConsole }) {
  const sectionRef = useRef(null);
  const surfaceRef = useRef(null);
  const idleImgRef = useRef(null);
  const idleTitleRef = useRef(null);
  const timersRef = useRef([]);
  const activeAgentRef = useRef(null);

  const [phase, setPhase] = useState(() => (getPrefersReducedMotion() ? 'built' : 'idle'));
  const [activeAgent, setActiveAgent] = useState(() => (getPrefersReducedMotion() ? 'branding' : null));
  const [runId, setRunId] = useState(0);
  const [swarmActive, setSwarmActive] = useState(false);
  const [buildPart, setBuildPart] = useState(0);
  const [isDissolving, setIsDissolving] = useState(false);
  const [hoveredTab, setHoveredTab] = useState(null);

  activeAgentRef.current = activeAgent;

  const clearTimers = useCallback(() => {
    timersRef.current.forEach((id) => window.clearTimeout(id));
    timersRef.current = [];
  }, []);

  const scheduleTimeout = useCallback((fn, ms) => {
    const id = window.setTimeout(fn, ms);
    timersRef.current.push(id);
    return id;
  }, []);

  useEffect(() => clearTimers, [clearTimers]);

  // Synchronized in-place swap from shrunk `#problem` card → smooth center zoom-in to full 100vw × 100svh
  useLayoutEffect(() => {
    const section = sectionRef.current;
    const surface = surfaceRef.current;
    if (!section || !surface) return undefined;

    const desktopFine = window.matchMedia?.('(min-width: 861px) and (pointer: fine) and (prefers-reduced-motion: no-preference)').matches;
    if (!desktopFine) return undefined;

    const runway = document.getElementById('threshold-results-runway');
    if (!runway) return undefined;

    const idleImg = idleImgRef.current;
    const idleTitle = idleTitleRef.current;

    const tl = gsap.timeline({
      scrollTrigger: {
        trigger: runway,
        start: 'top top',
        end: 'bottom bottom',
        scrub: true,
        onUpdate: (self) => {
          section.style.pointerEvents = self.progress >= 0.52 ? 'auto' : 'none';
        },
        onRefresh: (self) => {
          section.style.pointerEvents = self.progress >= 0.52 ? 'auto' : 'none';
        },
      },
    });

    // 0.00 → 0.42: hold hidden at small centered card scale matching `#problem`'s zoom-out
    tl.fromTo(
      surface,
      {
        scale: 0.34,
        opacity: 0,
        filter: 'blur(14px)',
        borderRadius: 28,
        borderColor: 'rgba(244, 243, 239, 0.22)',
      },
      {
        scale: 0.34,
        opacity: 0,
        filter: 'blur(14px)',
        borderRadius: 28,
        borderColor: 'rgba(244, 243, 239, 0.22)',
        duration: 0.42,
        ease: 'none',
      },
      0,
    );

    // 0.42 → 0.58: cross-swap IN at the exact centered small card size
    tl.to(
      surface,
      {
        scale: 0.42,
        opacity: 1,
        filter: 'blur(8px)',
        borderRadius: 26,
        duration: 0.16,
        ease: 'power1.out',
      },
      0.42,
    );

    // 0.58 → 1.00: zoom cleanly forward to razor-sharp full-bleed 100vw × 100svh
    tl.to(
      surface,
      {
        scale: 1,
        opacity: 1,
        filter: 'blur(0px)',
        borderRadius: 0,
        borderColor: 'rgba(244, 243, 239, 0.12)',
        duration: 0.42,
        ease: 'power2.out',
      },
      0.58,
    );

    if (idleImg) {
      tl.fromTo(
        idleImg,
        { scale: 1.16 },
        { scale: 1, duration: 0.42, ease: 'power2.out' },
        0.58,
      );
    }

    if (idleTitle) {
      tl.fromTo(
        idleTitle,
        { y: 28, opacity: 0.4 },
        { y: 0, opacity: 1, duration: 0.42, ease: 'power2.out' },
        0.58,
      );
    }

    // Sync initial pointerEvents immediately (e.g., direct load at `/#results`)
    if (tl.scrollTrigger) {
      section.style.pointerEvents = tl.scrollTrigger.progress >= 0.52 ? 'auto' : 'none';
    }

    return () => {
      tl.scrollTrigger?.kill();
      tl.kill();
      section.style.pointerEvents = '';
      gsap.set(surface, { clearProps: 'transform,opacity,filter,borderRadius,borderColor' });
      if (idleImg) gsap.set(idleImg, { clearProps: 'transform' });
      if (idleTitle) gsap.set(idleTitle, { clearProps: 'transform,opacity' });
    };
  }, []);

  const handleBuildComplete = useCallback(() => {
    setSwarmActive(false);
    setBuildPart(0);
  }, []);

  function handleOpenPicker() {
    clearTimers();
    setPhase('picker');
  }

  function handleSelectAgent(agentId) {
    clearTimers();
    const hadActiveBuild = Boolean(activeAgentRef.current);

    if (!hadActiveBuild) {
      setIsDissolving(false);
      setActiveAgent(agentId);
      setPhase('built');
      setRunId((n) => n + 1);
      setSwarmActive(true);
      return;
    }

    setSwarmActive(false);
    setBuildPart(0);
    setIsDissolving(true);
    scheduleTimeout(() => {
      setActiveAgent(agentId);
      setPhase('built');
      setRunId((n) => n + 1);
      setIsDissolving(false);
      setSwarmActive(true);
    }, DISSOLVE_MS);
  }

  const showTopRail = phase === 'built';
  const showIdleBackdrop = phase === 'idle' || phase === 'picker';
  const statusMark = buildPart > 0 ? `Results · 0${buildPart} / 03` : 'Results';

  return (
    <section
      ref={sectionRef}
      id="results-stage"
      tabIndex={-1}
      data-nav-surface="dark"
      className="mos-swarm-section"
      aria-labelledby="ws-workspace-label"
    >
      <div ref={surfaceRef} className="mos-swarm-surface">
        {/* Atmospheric twilight pavilion backdrop visible during idle/picker */}
        <div
          className={`mos-swarm-idle-backdrop ${showIdleBackdrop ? '' : 'is-hidden'}`}
          aria-hidden="true"
        >
          <picture className="mos-swarm-idle-pic">
            <source srcSet="/assets/editorial/swarm-events.webp" type="image/webp" />
            <img
              ref={idleImgRef}
              className="mos-swarm-idle-img"
              src="/assets/editorial/swarm-events.jpg"
              alt=""
              width="1440"
              height="810"
              loading="eager"
              decoding="sync"
            />
          </picture>
          <div className="mos-swarm-idle-scrim" />
        </div>

        {/* Full-section 60-cursor (3 × 20) deliberate live-loading swarm Canvas */}
        <DomSwarmOverlay
          containerRef={surfaceRef}
          runId={runId}
          active={swarmActive}
          activeAgent={activeAgent || 'branding'}
          onPhaseChange={setBuildPart}
          onComplete={handleBuildComplete}
        />

        {/* Full-bleed Results workspace */}
        <div id="how-its-built" tabIndex={-1} className="mos-swarm-inner">
          <header className="mos-swarm-topbar">
            <span
              id="ws-workspace-label"
              className={`mos-swarm-mark ${buildPart > 0 ? 'is-building' : ''}`}
            >
              {statusMark}
            </span>

            {showTopRail && (
              <div
                className="mos-swarm-rail"
                role="tablist"
                aria-label="Choose an agent"
                onMouseLeave={() => setHoveredTab(null)}
              >
                {ALL_LANES.map((tab, idx) => {
                  const isActive = activeAgent === tab.id;
                  const liftState = hoveredTab === null
                    ? undefined
                    : hoveredTab === idx
                      ? 'self'
                      : Math.abs(hoveredTab - idx) === 1
                        ? 'neighbor'
                        : undefined;
                  return (
                    <motion.span
                      key={tab.id}
                      layout
                      initial={{ opacity: 0, y: -6, scale: 0.94 }}
                      animate={{ opacity: 1, y: 0, scale: 1 }}
                      transition={{ type: 'spring', stiffness: 380, damping: 26 }}
                      className="mos-swarm-tab-lift"
                      data-lift={liftState}
                      onMouseEnter={() => setHoveredTab(idx)}
                    >
                      <button
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        className={`mos-swarm-rail-btn ${isActive ? 'is-active' : ''} ${tab.id === 'triage' ? 'is-triage' : ''}`}
                        onClick={() => handleSelectAgent(tab.id)}
                      >
                        {tab.label}
                      </button>
                    </motion.span>
                  );
                })}
              </div>
            )}
          </header>

          {/* Full-screen 100svh stage */}
          <div className="mos-swarm-stage">
            <AnimatePresence>
              {phase === 'idle' && (
                <motion.div
                  key="idle"
                  className="mos-swarm-center"
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0, y: -10, scale: 0.96 }}
                  transition={{ duration: 0.34, ease: [0.22, 1, 0.36, 1] }}
                >
                  <div className="mos-swarm-idle-stack">
                    <h2 ref={idleTitleRef} className="mos-swarm-idle-title">
                      Results
                    </h2>
                    <p className="mos-swarm-idle-sub">
                      Choose a specialist to assemble live.
                    </p>
                    <motion.button
                      type="button"
                      className="mos-swarm-trigger"
                      onClick={handleOpenPicker}
                      whileHover={{ scale: 1.04 }}
                      whileTap={{ scale: 0.96 }}
                      transition={TRIGGER_SPRING}
                    >
                      <span className="mos-swarm-trigger-dot" aria-hidden="true" />
                      <Plus size={16} strokeWidth={2.2} aria-hidden="true" />
                      <span>Choose an agent</span>
                    </motion.button>
                  </div>
                </motion.div>
              )}

              {phase === 'picker' && (
                <motion.div
                  key="picker"
                  className="mos-swarm-center"
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0, scale: 0.97 }}
                  transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
                >
                  <div className="mos-swarm-picker-stack">
                    <p className="mos-swarm-idle-sub">
                      Pick any lane — the swarm builds only what you select.
                    </p>
                    <div className="mos-swarm-unfurl" role="group" aria-label="Choose an agent">
                      {ALL_LANES.map((item, idx) => (
                        <motion.button
                          key={item.id}
                          type="button"
                          className={`mos-swarm-pill ${item.id === 'triage' ? 'is-triage' : ''}`}
                          initial={{ opacity: 0, y: 16, scale: 0.88 }}
                          animate={{ opacity: 1, y: 0, scale: 1 }}
                          transition={{
                            type: 'spring',
                            stiffness: 340,
                            damping: 24,
                            delay: idx * 0.045,
                          }}
                          whileHover={{ scale: 1.05 }}
                          whileTap={{ scale: 0.96 }}
                          onClick={() => handleSelectAgent(item.id)}
                        >
                          {item.label}
                        </motion.button>
                      ))}
                    </div>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {showTopRail && activeAgent && (
              <div
                key={`build-${activeAgent}-${runId}`}
                className={`mos-swarm-build-wrap ${isDissolving ? 'is-dissolving' : ''}`}
              >
                <SwarmBuildStage agentId={activeAgent} />
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
