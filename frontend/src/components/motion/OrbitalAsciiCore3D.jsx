import { useEffect, useRef } from 'react';

/**
 * Interactive 3D Interlocking Stippled ASCII Orbital Core
 * - Supports continuous scroll-driven choreography (`choreoRef`):
 *   - Screen-space horizontal/vertical travel (`xFrac`, `yFrac`)
 *   - Individual per-ring exploded separation (`separation`: 0 -> 1) + per-ring additional tilt
 *   - Restrained yaw/pitch/scale shifts with frame-rate independent exponential damping (1 - e^(-dt/tau))
 *   - Live per-ring callout highlight weights (`ringWeights[0..2]` + `rimEmphasis`)
 * - Preserves live Hooke's-law cursor spring-parting with surgical vermilion glint.
 * - Sleeps at 0% CPU offscreen via IntersectionObserver; static under prefers-reduced-motion.
 */

const GLYPHS = ['0', '1', '#', '+', '·', '.', '0', '1', '▪', '▫'];
const FONT_STACK = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const DEG = Math.PI / 180;

// Individual ring exploded offsets (vertical architectural stack with clean horizontal clearance from right copy)
const RING_EXPLODE = [
  { ox: -0.18, oy: -0.46, oz: 0.14, tiltRad: 12 * DEG },
  { ox: 0.0, oy: 0.0, oz: -0.18, tiltRad: -8 * DEG },
  { ox: 0.14, oy: 0.46, oz: 0.14, tiltRad: 12 * DEG },
];

function makeRng(seed) {
  let s = (seed >>> 0) || 1;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let r = Math.imul(s ^ (s >>> 15), 1 | s);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

function buildOrbitalParticles() {
  const rnd = makeRng(4207);
  const particles = [];

  // 1) Crisp outer circular sphere silhouette band (unmistakably ROUND at rest; opens & softens while exploded)
  const rimCount = 320;
  for (let i = 0; i < rimCount; i += 1) {
    const theta = (i / rimCount) * Math.PI * 2 + (rnd() - 0.5) * 0.04;
    const radialJitter = (rnd() - 0.5) * 0.11;
    const zBand = (rnd() - 0.5) * 0.34;
    const glyphIdx = Math.floor(rnd() * GLYPHS.length);
    const kind = rnd() < 0.52 ? 'dot' : rnd() < 0.76 ? 'square' : 'char';

    particles.push({
      ringIdx: -2,
      baseAngle: theta,
      rad: 0.96 + radialJitter,
      zBand,
      ringSpeed: 0.09,
      glyphIdx,
      kind,
      isAccent: rnd() < 0.045,
      sizeMul: 0.58 + rnd() * 0.44,
      phase: rnd() * Math.PI * 2,
      dx: 0,
      dy: 0,
      vx: 0,
      vy: 0,
      disturb: 0,
    });
  }

  // 2) 3 interlocking circular great-circle ribbons inside the sphere
  const rings = [
    { rx: 0.96, ry: 0.96, tiltX: 0.68, tiltY: 0.34, tiltZ: -0.58, count: 250, spread: 0.064, speed: 0.18 },
    { rx: 0.96, ry: 0.96, tiltX: -0.64, tiltY: -0.32, tiltZ: 0.62, count: 250, spread: 0.064, speed: -0.16 },
    { rx: 0.95, ry: 0.95, tiltX: 1.24, tiltY: 0.18, tiltZ: 0.10, count: 220, spread: 0.058, speed: 0.12 },
  ];

  rings.forEach((ring, ringIdx) => {
    const cx = Math.cos(ring.tiltX);
    const sx = Math.sin(ring.tiltX);
    const cy = Math.cos(ring.tiltY);
    const sy = Math.sin(ring.tiltY);
    const cz = Math.cos(ring.tiltZ);
    const sz = Math.sin(ring.tiltZ);

    for (let i = 0; i < ring.count; i += 1) {
      const baseAngle = (i / ring.count) * Math.PI * 2 + (rnd() - 0.5) * 0.06;
      const radialJitter = (rnd() - 0.5) * 2 * ring.spread;
      const depthJitter = (rnd() - 0.5) * 2 * ring.spread;
      const glyphIdx = Math.floor(rnd() * GLYPHS.length);
      const kind = rnd() < 0.50 ? 'dot' : rnd() < 0.72 ? 'square' : 'char';
      const isAccent = rnd() < 0.055;

      particles.push({
        ringIdx,
        rx: ring.rx,
        ry: ring.ry,
        cx,
        sx,
        cy,
        sy,
        cz,
        sz,
        baseAngle,
        radialJitter,
        depthJitter,
        ringSpeed: ring.speed,
        glyphIdx,
        kind,
        isAccent,
        sizeMul: 0.58 + rnd() * 0.48,
        phase: rnd() * Math.PI * 2,
        dx: 0,
        dy: 0,
        vx: 0,
        vy: 0,
        disturb: 0,
      });
    }
  });

  return particles;
}

export function OrbitalAsciiCore3D({ choreoRef = null, surface = 'dark', className = '' }) {
  const rootRef = useRef(null);
  const canvasRef = useRef(null);

  useEffect(() => {
    const root = rootRef.current;
    const canvas = canvasRef.current;
    if (!root || !canvas) return undefined;
    const ctx = canvas.getContext('2d');
    if (!ctx) return undefined;

    const particles = buildOrbitalParticles();
    const projected = new Array(particles.length);

    let width = 1;
    let height = 1;
    let dpr = 1;
    let visible = true;
    let disposed = false;
    let rafId = 0;
    let lastNow = -1;
    let simTime = 0;
    let initializedPose = false;

    // Smooth damped render state (frame-rate independent exponential smoothing)
    const cur = {
      xFrac: 0.22,
      yFrac: 0,
      separation: 0,
      yaw: -12 * DEG,
      pitch: 6 * DEG,
      scale: 0.94,
      ringWeights: [0, 0, 0],
      rimEmphasis: 0,
    };

    const pointer = { x: -9999, y: -9999, vx: 0, vy: 0, active: false };
    const mq = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null;

    function resize() {
      const rect = root.getBoundingClientRect();
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }

    const ro = new ResizeObserver(resize);
    ro.observe(root);
    resize();

    function onPointerMove(e) {
      const rect = root.getBoundingClientRect();
      const nx = e.clientX - rect.left;
      const ny = e.clientY - rect.top;
      if (pointer.active) {
        pointer.vx = Math.max(-45, Math.min(45, nx - pointer.x));
        pointer.vy = Math.max(-45, Math.min(45, ny - pointer.y));
      } else {
        pointer.vx = 0;
        pointer.vy = 0;
      }
      pointer.x = nx;
      pointer.y = ny;
      pointer.active = true;
    }

    function onPointerLeave() {
      pointer.active = false;
      pointer.vx = 0;
      pointer.vy = 0;
    }

    root.addEventListener('pointermove', onPointerMove, { passive: true });
    root.addEventListener('pointerenter', onPointerMove, { passive: true });
    root.addEventListener('pointerleave', onPointerLeave);
    root.addEventListener('pointercancel', onPointerLeave);

    function renderFrame(now) {
      const dt = lastNow < 0 ? 0.016 : Math.min(0.05, (now - lastNow) / 1000);
      lastNow = now;
      const reduce = Boolean(mq?.matches);

      if (!reduce) {
        simTime += dt;
      }

      const target = choreoRef?.current;
      if (target) {
        const shouldSnap = !initializedPose || reduce || target.snap;
        if (shouldSnap) {
          cur.xFrac = target.xFrac ?? 0;
          cur.yFrac = target.yFrac ?? 0;
          cur.separation = target.separation ?? 0;
          cur.yaw = target.yaw ?? 0;
          cur.pitch = target.pitch ?? 0;
          cur.scale = target.scale ?? 1;
          cur.rimEmphasis = target.rimEmphasis ?? 0;
          const rw = target.ringWeights;
          cur.ringWeights[0] = rw?.[0] ?? 0;
          cur.ringWeights[1] = rw?.[1] ?? 0;
          cur.ringWeights[2] = rw?.[2] ?? 0;
          target.snap = false;
          initializedPose = true;
        } else {
          // Frame-rate independent exponential damping (modest constants tuned to pair cleanly with Lenis)
          const aPos = 1 - Math.exp(-dt / 0.085);
          const aSep = 1 - Math.exp(-dt / 0.105);
          const aRot = 1 - Math.exp(-dt / 0.12);
          const aScale = 1 - Math.exp(-dt / 0.085);
          const aEmph = 1 - Math.exp(-dt / 0.14);

          cur.xFrac += ((target.xFrac ?? 0) - cur.xFrac) * aPos;
          cur.yFrac += ((target.yFrac ?? 0) - cur.yFrac) * aPos;
          cur.separation += ((target.separation ?? 0) - cur.separation) * aSep;
          cur.yaw += ((target.yaw ?? 0) - cur.yaw) * aRot;
          cur.pitch += ((target.pitch ?? 0) - cur.pitch) * aRot;
          cur.scale += ((target.scale ?? 1) - cur.scale) * aScale;
          cur.rimEmphasis += ((target.rimEmphasis ?? 0) - cur.rimEmphasis) * aEmph;

          const rw = target.ringWeights;
          cur.ringWeights[0] += ((rw?.[0] ?? 0) - cur.ringWeights[0]) * aEmph;
          cur.ringWeights[1] += ((rw?.[1] ?? 0) - cur.ringWeights[1]) * aEmph;
          cur.ringWeights[2] += ((rw?.[2] ?? 0) - cur.ringWeights[2]) * aEmph;
        }
      }

      const sep = Math.max(0, Math.min(1, cur.separation));
      const sepScale = target?.mobile ? 0.55 : 1.0;

      // Global subtle spin + choreographed yaw/pitch
      const globalRotY = simTime * 0.21 + cur.yaw;
      const globalRotX = Math.sin(simTime * 0.16) * 0.14 + cur.pitch;
      const cGY = Math.cos(globalRotY);
      const sGY = Math.sin(globalRotY);
      const cGX = Math.cos(globalRotX);
      const sGX = Math.sin(globalRotX);

      // Screen-space anchor translated strictly as a fraction of viewport dimensions
      const centerX = width * (0.5 + cur.xFrac);
      const centerY = height * (0.5 + cur.yFrac);
      const baseRadius = Math.min(width * 0.34, height * 0.42, 340);
      const radius = baseRadius * cur.scale;
      const fov = 4.4;

      const repelRadius = Math.max(88, Math.min(155, radius * 0.54));
      const springK = 0.056;
      const damping = 0.84;

      // Precompute extra per-ring tilt trig for the exploded state
      const ringTiltCos = [1, 1, 1];
      const ringTiltSin = [0, 0, 0];
      for (let r = 0; r < 3; r += 1) {
        const extra = RING_EXPLODE[r].tiltRad * sep;
        ringTiltCos[r] = Math.cos(extra);
        ringTiltSin[r] = Math.sin(extra);
      }

      for (let i = 0; i < particles.length; i += 1) {
        const p = particles[i];

        if (p.ringIdx === -2) {
          // Outer circular silhouette rim (expands gently & dims during exploded view so 3 rings dominate)
          const ang = p.baseAngle + simTime * p.ringSpeed;
          const rimRad = p.rad * (1 + 0.14 * sep * sepScale);
          const rimX = Math.cos(ang) * rimRad;
          const rimY = Math.sin(ang) * rimRad;
          const rimZ = p.zBand * Math.cos(simTime * 0.35 + p.phase);
          const safeRimZ = Math.min(fov - 0.55, rimZ);
          const perspRim = fov / (fov - safeRimZ);
          const homeX = centerX + rimX * radius * perspRim;
          const homeY = centerY + rimY * radius * perspRim;

          if (!reduce) {
            if (pointer.active) {
              const curX = homeX + p.dx;
              const curY = homeY + p.dy;
              const rx = curX - pointer.x;
              const ry = curY - pointer.y;
              const dist = Math.hypot(rx, ry);
              if (dist < repelRadius && dist > 0.001) {
                const falloff = 1 - dist / repelRadius;
                const force = falloff * falloff * 14.0;
                const nx = rx / dist;
                const ny = ry / dist;
                p.vx += nx * force - ny * force * 0.28 + pointer.vx * falloff * 0.18;
                p.vy += ny * force + nx * force * 0.28 + pointer.vy * falloff * 0.18;
                p.disturb = Math.min(1, p.disturb + falloff * 0.55);
              }
            }
            p.vx += -p.dx * springK;
            p.vy += -p.dy * springK;
            p.vx *= damping;
            p.vy *= damping;
            p.dx += p.vx;
            p.dy += p.vy;
            p.disturb *= 0.92;
          } else {
            p.dx = 0;
            p.dy = 0;
            p.disturb = 0;
          }

          projected[i] = { p, x: homeX + p.dx, y: homeY + p.dy, z: safeRimZ, persp: perspRim };
          continue;
        }

        // Individual interlocking orbital ring (original orientation preserved + additive exploded offset & tilt)
        const ang = p.baseAngle + simTime * p.ringSpeed;
        const lx = Math.cos(ang) * (p.rx + p.radialJitter);
        const ly = Math.sin(ang) * (p.ry + p.radialJitter);
        const lz = p.depthJitter;

        const y1 = ly * p.cx - lz * p.sx;
        const z1 = ly * p.sx + lz * p.cx;
        const x2 = lx * p.cy + z1 * p.sy;
        const z2 = -lx * p.sy + z1 * p.cy;
        let x3 = x2 * p.cz - y1 * p.sz;
        let y3 = x2 * p.sz + y1 * p.cz;
        let z3 = z2;

        // Apply additive per-ring tilt + separation vector during Beat 2
        if (sep > 0.0005) {
          const rIdx = p.ringIdx;
          const tc = ringTiltCos[rIdx];
          const ts = ringTiltSin[rIdx];
          const tx = x3 * tc - y3 * ts;
          const ty = x3 * ts + y3 * tc;
          x3 = tx;
          y3 = ty;
        }

        // Global 3D spin + choreographed yaw/pitch
        const gx1 = x3 * cGY + z3 * sGY;
        const gz1 = -x3 * sGY + z3 * cGY;
        const gy2 = y3 * cGX - gz1 * sGX;
        const gz2 = y3 * sGX + gz1 * cGX;

        // Add ring separation in composition space so all 3 rings separate cleanly along consistent screen vectors
        const ex = RING_EXPLODE[p.ringIdx];
        const finalX = gx1 + ex.ox * sep * sepScale;
        const finalY = gy2 + ex.oy * sep * sepScale;
        const finalZ = gz2 + ex.oz * sep * sepScale;

        const safeZ = Math.min(fov - 0.55, finalZ);
        const persp = fov / (fov - safeZ);
        const homeX = centerX + finalX * radius * persp;
        const homeY = centerY + finalY * radius * persp;

        if (!reduce) {
          if (pointer.active) {
            const curX = homeX + p.dx;
            const curY = homeY + p.dy;
            const rx = curX - pointer.x;
            const ry = curY - pointer.y;
            const dist = Math.hypot(rx, ry);
            if (dist < repelRadius && dist > 0.001) {
              const falloff = 1 - dist / repelRadius;
              const force = falloff * falloff * 14.0;
              const nx = rx / dist;
              const ny = ry / dist;
              p.vx += nx * force - ny * force * 0.28 + pointer.vx * falloff * 0.18;
              p.vy += ny * force + nx * force * 0.28 + pointer.vy * falloff * 0.18;
              p.disturb = Math.min(1, p.disturb + falloff * 0.55);
            }
          }

          p.vx += -p.dx * springK;
          p.vy += -p.dy * springK;
          p.vx *= damping;
          p.vy *= damping;
          p.dx += p.vx;
          p.dy += p.vy;
          p.disturb *= 0.92;
        } else {
          p.dx = 0;
          p.dy = 0;
          p.disturb = 0;
        }

        projected[i] = { p, x: homeX + p.dx, y: homeY + p.dy, z: safeZ, persp };
      }

      pointer.vx *= 0.78;
      pointer.vy *= 0.78;

      projected.sort((a, b) => a.z - b.z);

      const isLight = surface === 'light';
      const primaryRgb = isLight ? '9, 9, 11' : '244, 243, 239';
      const secondaryRgb = isLight ? '20, 20, 24' : '164, 162, 154';
      const vermilionRgb = isLight ? '217, 56, 23' : '255, 90, 55';

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';

      // Center-headline breathing soften ONLY when the Orb is centered (Beat 3)
      const centeredFactor = Math.max(0, 1 - Math.abs(cur.xFrac) / 0.10) * (1 - sep);
      const tick = Math.floor(simTime * 10);

      for (let i = 0; i < projected.length; i += 1) {
        const { p, x, y, z, persp } = projected[i];
        if (x < -24 || x > width + 24 || y < -24 || y > height + 24) continue;

        const depth01 = Math.max(0, Math.min(1, (z + 1.2) / 2.4));

        // Emphasize active ring corresponding to Beat 2's active callout (01..04)
        let emphasisBoost = 0;
        let rimDim = 1;
        if (p.ringIdx === -2) {
          rimDim = 1 - sep * (0.68 - cur.rimEmphasis * 0.45);
          emphasisBoost = cur.rimEmphasis * 0.22;
        } else {
          const rw = cur.ringWeights[p.ringIdx] ?? 0;
          emphasisBoost = rw * 0.26 * sep;
        }

        let centerBreath = 1;
        if (centeredFactor > 0.01) {
          const distFromCenter = Math.hypot((x - centerX) / Math.max(1, radius), (y - centerY) / Math.max(1, radius));
          const soft = Math.min(1, 0.24 + Math.max(0, distFromCenter - 0.18) * 1.15);
          centerBreath = 1 - centeredFactor * (1 - soft);
        }

        const baseAlpha = isLight ? 0.36 : 0.13;
        const depthAlpha = isLight ? 0.64 : 0.58;
        const alpha = Math.min(
          0.98,
          (baseAlpha + depth01 * depthAlpha + emphasisBoost + p.disturb * 0.28) * rimDim * centerBreath,
        );
        if (alpha < 0.02) continue;

        let rgb = p.isAccent ? vermilionRgb : depth01 > 0.46 ? primaryRgb : secondaryRgb;
        if (p.disturb > 0.32) {
          rgb = vermilionRgb;
        } else if (p.ringIdx >= 0 && cur.ringWeights[p.ringIdx] > 0.55 && sep > 0.45 && p.isAccent) {
          rgb = vermilionRgb;
        } else if (p.ringIdx === -2 && cur.rimEmphasis > 0.55 && sep > 0.45 && (i % 7 === 0)) {
          rgb = vermilionRgb;
        }

        ctx.fillStyle = `rgba(${rgb}, ${alpha.toFixed(3)})`;

        const lightBoost = isLight ? 1.24 : 1;
        const scale = Math.max(0.55, Math.min(1.45, persp)) * p.sizeMul * lightBoost;

        if (p.kind === 'dot') {
          const r = Math.max(0.85, 1.55 * scale);
          ctx.beginPath();
          ctx.arc(x, y, r, 0, Math.PI * 2);
          ctx.fill();
        } else if (p.kind === 'square') {
          const s = Math.max(1.5, 2.6 * scale);
          ctx.fillRect(x - s * 0.5, y - s * 0.5, s, s);
        } else {
          const fontPx = Math.max(8, Math.round(9.8 * scale));
          ctx.font = `500 ${fontPx}px ${FONT_STACK}`;
          const gIdx =
            p.disturb > 0.25 && !reduce
              ? (p.glyphIdx + tick + i) % GLYPHS.length
              : p.glyphIdx;
          ctx.fillText(GLYPHS[gIdx], x, y);
        }
      }
    }

    function loop(now) {
      rafId = 0;
      if (disposed || !visible) return;
      renderFrame(now);
      if (mq && mq.matches) return;
      rafId = window.requestAnimationFrame(loop);
    }

    const io = new IntersectionObserver(
      (entries) => {
        visible = Boolean(entries[0]?.isIntersecting);
        if (visible && !rafId && !disposed) {
          lastNow = -1;
          rafId = window.requestAnimationFrame(loop);
        }
      },
      { threshold: 0.01 },
    );
    io.observe(root);

    const onReducedChange = () => {
      if (visible && !rafId && !disposed) {
        lastNow = -1;
        rafId = window.requestAnimationFrame(loop);
      }
    };
    mq?.addEventListener?.('change', onReducedChange);

    rafId = window.requestAnimationFrame(loop);

    return () => {
      disposed = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      io.disconnect();
      ro.disconnect();
      mq?.removeEventListener?.('change', onReducedChange);
      root.removeEventListener('pointermove', onPointerMove);
      root.removeEventListener('pointerenter', onPointerMove);
      root.removeEventListener('pointerleave', onPointerLeave);
      root.removeEventListener('pointercancel', onPointerLeave);
    };
  }, [choreoRef, surface]);

  return (
    <div
      ref={rootRef}
      className={`mos-ascii-core${className ? ` ${className}` : ''}`}
      aria-hidden="true"
    >
      <canvas ref={canvasRef} className="mos-ascii-core-canvas" />
    </div>
  );
}
