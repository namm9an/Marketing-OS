import { useEffect, useRef } from 'react';
import { ArrowUpRight } from 'lucide-react';
import './assayFooter.css';

const INTERACT_RADIUS = 135;
const SPRING_K = 14;
const DAMPING = 0.82;

/**
 * Interactive edge-to-edge particle wordmark (`ASSAY`) revealed beneath the lifting footer curtain.
 * Inspired by `@kopp` Reel `Dhlw6kyh3nn`:
 * - `#3 Particle logo` (unitedcarriers.com): thousands of sampled dots reacting to cursor proximity
 * - `#6 Cursor light` (oryzo.ai): localized warm vermilion radial illumination following pointer
 * Pauses completely off-screen (`IntersectionObserver`) and falls back to crisp static wordmark on mobile/reduced-motion.
 */
function ParticleWordmarkCanvas() {
  const wrapRef = useRef(null);
  const canvasRef = useRef(null);

  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return undefined;

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    const narrow = window.matchMedia?.('(max-width: 767px)').matches;
    if (reduced || narrow) return undefined;

    const ctx = canvas.getContext('2d');
    if (!ctx) return undefined;

    let width = 0;
    let height = 0;
    let dpr = 1;
    let particles = [];
    let rafId = 0;
    let isVisible = false;
    let disposed = false;
    let prevTs = performance.now();

    const pointer = { x: -9999, y: -9999, active: false };

    const sampleWordmark = () => {
      const rect = wrap.getBoundingClientRect();
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      dpr = Math.min(window.devicePixelRatio || 1, 2);

      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const off = document.createElement('canvas');
      off.width = width;
      off.height = height;
      const octx = off.getContext('2d');
      if (!octx) return;

      const text = 'ASSAY';
      let fontSize = Math.round(height * 0.92);
      octx.font = `700 ${fontSize}px Roundo, sans-serif`;
      const measured = octx.measureText(text).width || 1;
      const targetW = width * 0.91;
      if (measured > 0) {
        fontSize = Math.min(Math.round(height * 0.96), Math.round(fontSize * (targetW / measured)));
      }
      octx.font = `700 ${fontSize}px Roundo, sans-serif`;
      octx.fillStyle = '#ffffff';
      octx.textAlign = 'center';
      octx.textBaseline = 'middle';
      octx.fillText(text, width * 0.5, height * 0.54);

      const imgData = octx.getImageData(0, 0, width, height).data;
      const step = width >= 1100 ? 6 : 5;
      const next = [];
      for (let y = 0; y < height; y += step) {
        for (let x = 0; x < width; x += step) {
          const alpha = imgData[(y * width + x) * 4 + 3];
          if (alpha > 110) {
            next.push({
              bx: x,
              by: y,
              x,
              y,
              vx: 0,
              vy: 0,
              phase: (x * 0.017 + y * 0.023) % (Math.PI * 2),
              size: step === 6 ? 1.75 : 1.5,
            });
          }
        }
      }
      particles = next;
    };

    const drawFrame = (ts) => {
      if (disposed || !isVisible) {
        rafId = 0;
        return;
      }

      const dt = Math.min(0.04, Math.max(0.001, (ts - prevTs) / 1000));
      prevTs = ts;
      const timeSec = ts * 0.001;

      ctx.clearRect(0, 0, width, height);

      // Subtle warm radial cursor light inside the obsidian vault (#6 Cursor light nuance)
      if (pointer.active) {
        const glow = ctx.createRadialGradient(
          pointer.x,
          pointer.y,
          8,
          pointer.x,
          pointer.y,
          INTERACT_RADIUS * 1.65,
        );
        glow.addColorStop(0, 'rgba(255, 90, 55, 0.14)');
        glow.addColorStop(0.5, 'rgba(255, 90, 55, 0.04)');
        glow.addColorStop(1, 'rgba(255, 90, 55, 0)');
        ctx.fillStyle = glow;
        ctx.fillRect(0, 0, width, height);
      }

      const rSq = INTERACT_RADIUS * INTERACT_RADIUS;
      for (let i = 0; i < particles.length; i += 1) {
        const p = particles[i];
        const breathY = Math.sin(timeSec * 1.4 + p.phase) * 0.7;
        const targetX = p.bx;
        const targetY = p.by + breathY;

        let heat = 0;
        if (pointer.active) {
          const dx = p.x - pointer.x;
          const dy = p.y - pointer.y;
          const distSq = dx * dx + dy * dy;
          if (distSq < rSq && distSq > 0.01) {
            const dist = Math.sqrt(distSq);
            const force = (1 - dist / INTERACT_RADIUS);
            heat = force;
            const push = force * force * 240 * dt;
            p.vx += (dx / dist) * push;
            p.vy += (dy / dist) * push;
          }
        }

        // dt-normalized spring return
        p.vx += (targetX - p.x) * SPRING_K * dt;
        p.vy += (targetY - p.y) * SPRING_K * dt;
        const dampFactor = Math.pow(DAMPING, dt * 60);
        p.vx *= dampFactor;
        p.vy *= dampFactor;
        p.x += p.vx;
        p.y += p.vy;

        if (heat > 0.06) {
          const r = Math.round(244 + (255 - 244) * heat);
          const g = Math.round(243 + (90 - 243) * heat);
          const b = Math.round(239 + (55 - 239) * heat);
          const rad = p.size + heat * 1.05;
          ctx.fillStyle = `rgb(${r}, ${g}, ${b})`;
          ctx.beginPath();
          ctx.arc(p.x, p.y, rad, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillStyle = 'rgba(244, 243, 239, 0.72)';
          ctx.fillRect(p.x - p.size * 0.5, p.y - p.size * 0.5, p.size, p.size);
        }
      }

      rafId = window.requestAnimationFrame(drawFrame);
    };

    const startLoop = () => {
      if (!rafId && isVisible && !disposed) {
        prevTs = performance.now();
        rafId = window.requestAnimationFrame(drawFrame);
      }
    };

    const onPointerMove = (e) => {
      const rect = wrap.getBoundingClientRect();
      pointer.x = e.clientX - rect.left;
      pointer.y = e.clientY - rect.top;
      pointer.active = true;
    };

    const onPointerLeave = () => {
      pointer.active = false;
    };

    const io = new IntersectionObserver(
      (entries) => {
        isVisible = Boolean(entries[0]?.isIntersecting);
        if (isVisible) startLoop();
      },
      { threshold: 0.01 },
    );
    io.observe(wrap);

    const onResize = () => sampleWordmark();
    window.addEventListener('resize', onResize);
    wrap.addEventListener('pointermove', onPointerMove);
    wrap.addEventListener('pointerleave', onPointerLeave);

    if (document.fonts?.ready) {
      document.fonts.ready.then(() => {
        if (!disposed) sampleWordmark();
      });
    } else {
      sampleWordmark();
    }

    return () => {
      disposed = true;
      io.disconnect();
      window.removeEventListener('resize', onResize);
      wrap.removeEventListener('pointermove', onPointerMove);
      wrap.removeEventListener('pointerleave', onPointerLeave);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <div ref={wrapRef} className="mos-footer-vault-inner" aria-hidden="true">
      <canvas ref={canvasRef} className="mos-footer-particle-canvas" />
      <span className="mos-footer-vault-static">ASSAY</span>
    </div>
  );
}

/**
 * Reel-Driven Signature Footer (`@kopp` Reel `Dhlw6kyh3nn`):
 * - Solid opaque lifting obsidian curtain (`lassie.ai` #4 logo reveal)
 * - Ultra-sparse editorial statement + single `Open console ↗` CTA + 2 airy link lists
 * - Sticky vault underneath holding the colossal interactive particle `ASSAY` wordmark (`#3` + `#6`)
 */
export function AssayFooter({ onOpenConsole }) {
  function handleConsoleClick(event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button) return;
    if (onOpenConsole) {
      event.preventDefault();
      onOpenConsole();
    }
  }

  return (
    <footer className="mos-footer" data-nav-surface="dark">
      {/* Stage 1: Solid opaque obsidian lifting curtain */}
      <div className="mos-footer-curtain">
        <div className="mos-footer-main">
          <div className="mos-footer-statement">
            <h2 className="mos-footer-title">Bring one brief. Inspect every claim.</h2>
            <a
              href="/console"
              className="mos-footer-btn"
              onClick={handleConsoleClick}
            >
              <span>Open console</span>
              <ArrowUpRight size={16} strokeWidth={2.2} aria-hidden="true" />
            </a>
          </div>

          <div className="mos-footer-links">
            <nav aria-label="Footer index">
              <span className="mos-footer-list-head">Index</span>
              <ul>
                <li><a href="#agents-stack">Agents</a></li>
                <li><a href="#platform-walkthrough">Platform</a></li>
                <li><a href="#results">Results</a></li>
                <li><a href="#top">Top</a></li>
              </ul>
            </nav>

            <nav aria-label="Footer build links">
              <span className="mos-footer-list-head">Build</span>
              <ul>
                <li>
                  <a href="/console" onClick={handleConsoleClick}>
                    Console
                  </a>
                </li>
                <li>
                  <a
                    href="https://github.com/namm9an/Marketing-OS"
                    target="_blank"
                    rel="noreferrer"
                  >
                    GitHub
                    <ArrowUpRight size={13} aria-hidden="true" />
                  </a>
                </li>
                <li>
                  <a href="/docs" target="_blank" rel="noreferrer">
                    API Docs
                    <ArrowUpRight size={13} aria-hidden="true" />
                  </a>
                </li>
              </ul>
            </nav>
          </div>
        </div>

        <div className="mos-footer-meta">
          <span>© 2026 Assay</span>
          <span>Five specialists · One corpus</span>
        </div>
      </div>

      {/* Stage 2: Sticky obsidian vault revealed as the curtain lifts away */}
      <div className="mos-footer-vault">
        <ParticleWordmarkCanvas />
      </div>
    </footer>
  );
}
