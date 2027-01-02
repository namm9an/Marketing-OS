import { useEffect, useRef } from 'react';

const AGENT_LABELS = {
  branding: 'Branding',
  pr: 'PR & Policy',
  product_marketing: 'Product',
  social: 'Social',
  events: 'Field Events',
  triage: 'Triage',
};

const PARTS = 3;
const CURSORS_PER_PART = 20;
const TOTAL_CURSORS = PARTS * CURSORS_PER_PART; // 60 small cursors (3 × 20)

// Deliberate 4.2s – 4.9s live-loading pacing (strictly easeInOutCubic for smooth assembly)
const ENTRY_DURATION_MS = 580;
const ENTRY_STAGGER_MS = 14;
const PART1_TRIGGER_RATIO = 0.82;
const PART1_FALLBACK_MS = 1480;
const PART2_TRIGGER_RATIO = 0.82;
const PART2_FALLBACK_MS = 2980;
const WIRE_FADE_MS = 480;
const LINE_FADE_MS = 360;
const EXIT_DURATION_MS = 720;

function clamp(v, min = 0, max = 1) {
  return v < min ? min : v > max ? max : v;
}

function smoothstep(edge0, edge1, x) {
  const t = clamp((x - edge0) / Math.max(0.0001, edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

function easeInOutCubic(t) {
  const c = clamp(t);
  return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2;
}

function easeOutCubic(t) {
  return 1 - Math.pow(1 - clamp(t), 3);
}

function easeInCubic(t) {
  const c = clamp(t);
  return c * c * c;
}

function quadBezier(p0, p1, p2, t) {
  const u = 1 - t;
  return u * u * p0 + 2 * u * t * p1 + t * t * p2;
}

function drawPointer(ctx, x, y, fill, stroke, alpha, scale = 1) {
  if (alpha <= 0.01) return;
  ctx.save();
  ctx.globalAlpha = clamp(alpha, 0, 1);
  ctx.translate(x, y);
  if (scale !== 1) ctx.scale(scale, scale);
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(8.2, 3.3);
  ctx.lineTo(4.6, 4.8);
  ctx.lineTo(3.3, 8.6);
  ctx.closePath();
  ctx.fillStyle = fill;
  ctx.fill();
  ctx.lineWidth = 0.9;
  ctx.strokeStyle = stroke;
  ctx.stroke();
  ctx.restore();
}

function drawCrosshair(ctx, x, y, color, alpha, scale = 1) {
  if (alpha <= 0.01) return;
  const r = 5 * scale;
  ctx.save();
  ctx.globalAlpha = clamp(alpha, 0, 1);
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.0;
  ctx.beginPath();
  ctx.moveTo(x - r, y);
  ctx.lineTo(x + r, y);
  ctx.moveTo(x, y - r);
  ctx.lineTo(x, y + r);
  ctx.stroke();
  ctx.restore();
}

function drawNamePill(ctx, x, y, label, bg, fg, border, alpha) {
  if (!label || alpha <= 0.01) return;
  ctx.save();
  ctx.globalAlpha = clamp(alpha, 0, 1);
  ctx.font = '500 9.5px Roundo, sans-serif';
  const tw = Math.ceil(ctx.measureText(label).width);
  const pw = tw + 12;
  const ph = 17;
  const px = x + 9;
  const py = y + 9;

  ctx.beginPath();
  ctx.roundRect(px, py, pw, ph, 8.5);
  ctx.fillStyle = bg;
  ctx.fill();
  if (border) {
    ctx.lineWidth = 1;
    ctx.strokeStyle = border;
    ctx.stroke();
  }
  ctx.fillStyle = fg;
  ctx.textBaseline = 'middle';
  ctx.fillText(label, px + 6, py + ph / 2 + 0.5);
  ctx.restore();
}

function drawSmartGuides(ctx, x, y, w, h, width, height, color, alpha) {
  if (alpha <= 0.01) return;
  ctx.save();
  ctx.globalAlpha = clamp(alpha, 0, 1);
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.setLineDash([3, 5]);
  ctx.beginPath();
  ctx.moveTo(0, Math.round(y) + 0.5);
  ctx.lineTo(width, Math.round(y) + 0.5);
  ctx.moveTo(0, Math.round(y + h) + 0.5);
  ctx.lineTo(width, Math.round(y + h) + 0.5);
  ctx.moveTo(Math.round(x) + 0.5, 0);
  ctx.lineTo(Math.round(x) + 0.5, height);
  ctx.moveTo(Math.round(x + w) + 0.5, 0);
  ctx.lineTo(Math.round(x + w) + 0.5, height);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.restore();
}

function restoreAllElements(container) {
  if (!container) return;
  const nodes = container.querySelectorAll('[data-swarm-el]');
  nodes.forEach((node) => {
    node.dataset.swarmBuilt = 'true';
    node.style.opacity = '';
    node.style.clipPath = '';
  });
}

function partitionTasksIntoThreeParts(tasks) {
  // Deterministic ordering by tier, vertical position, horizontal position
  const sorted = [...tasks].sort((a, b) => a.tier - b.tier || a.y - b.y || a.x - b.x);
  const tier2 = sorted.filter((t) => t.tier === 2);
  const tier2Mid = Math.ceil(tier2.length / 2);
  const tier2FirstHalf = new Set(tier2.slice(0, tier2Mid));

  for (let i = 0; i < sorted.length; i += 1) {
    const t = sorted[i];
    if (t.tier <= 0) {
      t.part = 0;
    } else if (t.tier === 1 || tier2FirstHalf.has(t)) {
      t.part = 1;
    } else {
      t.part = 2;
    }
  }

  // Fallback guard: guarantee every one of the 3 parts has real elements
  const counts = [0, 0, 0];
  sorted.forEach((t) => {
    counts[t.part] += 1;
  });

  if (counts.some((c) => c === 0) && sorted.length >= 3) {
    for (let i = 0; i < sorted.length; i += 1) {
      sorted[i].part = Math.min(2, Math.floor((i * PARTS) / sorted.length));
    }
  } else if (sorted.length < 3) {
    sorted.forEach((t, i) => {
      t.part = i % PARTS;
    });
  }

  return sorted;
}

/**
 * Evenly distribute EVERY part's 20 cursors across all 4 viewport edges (10%..90%)
 * so no squad ever clumps in one corner.
 */
function spawnPointForPart(part, localIdx, width, height) {
  const edge = (localIdx + part) % 4; // 0: top, 1: right, 2: bottom, 3: left
  const slot = Math.floor(localIdx / 4); // 0..4 per edge
  const frac = 0.1 + (slot / 4) * 0.8;
  const pad = 28;
  if (edge === 0) return { x: width * frac, y: -pad };
  if (edge === 1) return { x: width + pad, y: height * frac };
  if (edge === 2) return { x: width * (1 - frac), y: height + pad };
  return { x: -pad, y: height * (1 - frac) };
}

function createCursors(activeAgent, width, height) {
  const squadLeads = {
    0: {
      label: 'Grid',
      bg: '#f4f3ef',
      fg: '#09090b',
      border: 'rgba(9,9,11,0.2)',
      accent: false,
    },
    20: {
      label: AGENT_LABELS[activeAgent] || 'Specialist',
      bg: '#ff5a37',
      fg: '#ffffff',
      border: 'rgba(255,255,255,0.34)',
      accent: true,
    },
    40: {
      label: 'Audit',
      bg: '#242322',
      fg: '#f4f3ef',
      border: 'rgba(244,243,239,0.26)',
      accent: false,
    },
  };

  return Array.from({ length: TOTAL_CURSORS }, (_, id) => {
    const part = Math.floor(id / CURSORS_PER_PART);
    const localIdx = id % CURSORS_PER_PART;
    const named = squadLeads[id] || null;
    const isAccent = named ? named.accent : id % 4 === 0;
    const spawn = spawnPointForPart(part, localIdx, width, height);

    return {
      id,
      part,
      localIdx,
      named,
      accent: isAccent,
      fill: named ? named.bg : isAccent ? '#ff5a37' : '#f4f3ef',
      stroke: isAccent ? 'rgba(255,255,255,0.48)' : 'rgba(9,9,11,0.72)',
      x: spawn.x,
      y: spawn.y,
      spawnX: spawn.x,
      spawnY: spawn.y,
      alpha: 0,
      scale: 0.6,
      state: 'dormant', // 'dormant' | 'enter' | 'idle' | 'travel' | 'build' | 'helper' | 'exit' | 'gone'
      stateStart: 0,
      task: null,
      helperTask: null,
      helperRole: localIdx % 4, // 0: top-left, 1: top-right, 2: bottom-left, 3: center scan
      fromX: spawn.x,
      fromY: spawn.y,
      ctrlX: spawn.x,
      ctrlY: spawn.y,
      targetX: spawn.x,
      targetY: spawn.y,
      taskStart: 0,
      taskDuration: 0,
      exitX: spawn.x,
      exitY: spawn.y,
      exitCtrlX: spawn.x,
      exitCtrlY: spawn.y,
      exitStart: 0,
      isCrosshair: false,
    };
  });
}

function chooseExitArc(c, width, height) {
  const candidates = [
    { d: c.x, x: -72, y: c.y + (c.y - height * 0.5) * 0.14 },
    { d: width - c.x, x: width + 72, y: c.y + (c.y - height * 0.5) * 0.14 },
    { d: c.y, x: c.x + (c.x - width * 0.5) * 0.14, y: -64 },
    { d: height - c.y, x: c.x + (c.x - width * 0.5) * 0.14, y: height + 64 },
  ].sort((a, b) => a.d - b.d);

  const dest = candidates[0];
  const mx = (c.x + dest.x) * 0.5;
  const my = (c.y + dest.y) * 0.5;
  const dir = c.id % 2 === 0 ? 1 : -1;
  const dx = dest.x - c.x;
  const dy = dest.y - c.y;
  const len = Math.max(1, Math.hypot(dx, dy));
  return {
    exitX: dest.x,
    exitY: dest.y,
    exitCtrlX: mx + (-dy / len) * 28 * dir,
    exitCtrlY: my + (dx / len) * 28 * dir,
  };
}

function drawTaskOverlay(ctx, task, t, ghostAlpha, width, height) {
  const alpha = clamp(ghostAlpha, 0, 1);
  if (alpha <= 0.01) return;

  if (task.kind === 'rect' || task.kind === 'media') {
    const curW = Math.max(2, task.w * t);
    const curH = Math.max(2, task.h * t);
    const isAccent = task.accent || task.kind === 'media';
    const wireColor = isAccent ? 'rgba(255, 90, 55, 0.85)' : 'rgba(244, 243, 239, 0.5)';
    const fillColor = isAccent ? 'rgba(255, 90, 55, 0.055)' : 'rgba(244, 243, 239, 0.03)';

    if (task.w > 140 || isAccent) {
      drawSmartGuides(
        ctx,
        task.x,
        task.y,
        curW,
        curH,
        width,
        height,
        isAccent ? 'rgba(255, 90, 55, 0.2)' : 'rgba(244, 243, 239, 0.1)',
        alpha * (1 - t * 0.35),
      );
    }

    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.fillStyle = fillColor;
    ctx.fillRect(task.x, task.y, curW, curH);

    // Subtle diagonal loading shimmer inside media plates while image is assembling
    if (task.kind === 'media' && t < 0.88 && curW > 20 && curH > 20) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(task.x, task.y, curW, curH);
      ctx.clip();
      const bandX = task.x + (t * 1.4 - 0.25) * task.w;
      const grad = ctx.createLinearGradient(bandX - 90, task.y, bandX + 90, task.y + curH);
      grad.addColorStop(0, 'rgba(244, 243, 239, 0)');
      grad.addColorStop(0.5, 'rgba(244, 243, 239, 0.14)');
      grad.addColorStop(1, 'rgba(244, 243, 239, 0)');
      ctx.fillStyle = grad;
      ctx.fillRect(task.x, task.y, curW, curH);
      ctx.restore();
    }

    ctx.strokeStyle = wireColor;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(
      Math.round(task.x) + 0.5,
      Math.round(task.y) + 0.5,
      Math.round(curW),
      Math.round(curH),
    );
    ctx.setLineDash([]);

    // 4 crisp corner handles
    const hs = 3.5;
    const corners = [
      [task.x, task.y],
      [task.x + curW, task.y],
      [task.x, task.y + curH],
      [task.x + curW, task.y + curH],
    ];
    ctx.fillStyle = '#09090b';
    ctx.strokeStyle = wireColor;
    for (let k = 0; k < corners.length; k += 1) {
      ctx.fillRect(corners[k][0] - hs / 2, corners[k][1] - hs / 2, hs, hs);
      ctx.strokeRect(corners[k][0] - hs / 2, corners[k][1] - hs / 2, hs, hs);
    }

    // Small live dimension badge
    const dimLabel = `${Math.round(curW)} × ${Math.round(curH)}`;
    ctx.font = '500 9px Roundo, sans-serif';
    const tw = Math.ceil(ctx.measureText(dimLabel).width + 9);
    const by = Math.max(4, task.y - 16);
    ctx.fillStyle = isAccent ? '#ff5a37' : '#f4f3ef';
    ctx.beginPath();
    ctx.roundRect(task.x, by, tw, 13, 3);
    ctx.fill();
    ctx.fillStyle = isAccent ? '#ffffff' : '#09090b';
    ctx.textBaseline = 'middle';
    ctx.fillText(dimLabel, task.x + 4.5, by + 7);
    ctx.restore();
    return;
  }

  if (task.kind === 'line') {
    const isVertical = task.h > task.w;
    const ex = isVertical ? task.x : task.x + task.w * t;
    const ey = isVertical ? task.y + task.h * t : task.y;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = task.accent ? '#ff5a37' : 'rgba(244, 243, 239, 0.72)';
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    ctx.moveTo(task.x, task.y);
    ctx.lineTo(ex, ey);
    ctx.stroke();

    ctx.fillStyle = task.accent ? '#ff5a37' : '#f4f3ef';
    ctx.beginPath();
    ctx.arc(ex, ey, 2.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
    return;
  }

  if (task.kind === 'text') {
    const curX = task.x + task.w * t;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.fillStyle = '#ff5a37';
    ctx.fillRect(Math.round(curX), task.y + 2, 1.8, Math.max(11, task.h - 4));
    ctx.restore();
  }
}

/**
 * 60-cursor (3 parts × 20 small cursors) deliberate 4.2s–4.9s DOM-walking build engine.
 * - Uses strictly easeInOutCubic for readable, unhurried live-loading assembly
 * - Even 4-edge spawn distribution across every wave (zero top-left clumping)
 * - Reports active part (1, 2, 3, or 0) via `onPhaseChange`
 */
export function DomSwarmOverlay({
  containerRef,
  runId = 0,
  active = false,
  activeAgent = 'branding',
  onPhaseChange,
  onComplete,
}) {
  const canvasRef = useRef(null);
  const onCompleteRef = useRef(onComplete);
  const onPhaseChangeRef = useRef(onPhaseChange);
  onCompleteRef.current = onComplete;
  onPhaseChangeRef.current = onPhaseChange;

  useEffect(() => {
    const container = containerRef?.current;
    const canvas = canvasRef.current;
    if (!container || !canvas || !active || runId <= 0) {
      onPhaseChangeRef.current?.(0);
      return undefined;
    }

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    const narrow = window.matchMedia?.('(max-width: 767px)').matches;
    if (reduced || narrow) {
      restoreAllElements(container);
      onPhaseChangeRef.current?.(0);
      onCompleteRef.current?.();
      return undefined;
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) {
      restoreAllElements(container);
      onPhaseChangeRef.current?.(0);
      onCompleteRef.current?.();
      return undefined;
    }

    const rect = container.getBoundingClientRect();
    const width = Math.max(1, Math.round(rect.width));
    const height = Math.max(1, Math.round(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // 1. Walk real DOM blueprint
    const nodes = Array.from(container.querySelectorAll('[data-swarm-el]'));
    const rawTasks = nodes
      .map((node) => {
        const r = node.getBoundingClientRect();
        node.dataset.swarmBuilt = 'false';
        node.style.opacity = '0';
        node.style.clipPath = '';
        return {
          node,
          kind: node.dataset.swarmKind || 'rect',
          tier: Number(node.dataset.swarmTier ?? 1),
          x: r.left - rect.left,
          y: r.top - rect.top,
          w: Math.max(2, r.width),
          h: Math.max(2, r.height),
          accent: node.dataset.swarmAccent === 'true',
          part: 0,
          claimed: false,
          done: false,
          progress: 0,
          fadeStart: 0,
        };
      })
      .filter((t) => t.w > 1 && t.h > 1);

    if (!rawTasks.length) {
      restoreAllElements(container);
      onPhaseChangeRef.current?.(0);
      onCompleteRef.current?.();
      return undefined;
    }

    const tasks = partitionTasksIntoThreeParts(rawTasks);
    const partTasks = [
      tasks.filter((t) => t.part === 0),
      tasks.filter((t) => t.part === 1),
      tasks.filter((t) => t.part === 2),
    ];

    const cursors = createCursors(activeAgent, width, height);
    const partLaunched = [false, false, false];
    const partExiting = [false, false, false];
    const partExitDone = [false, false, false];

    const startTs = performance.now();
    let prevTs = startTs;
    let rafId = 0;
    let finished = false;
    let reportedPhase = 0;

    const reportPhase = (p) => {
      if (reportedPhase !== p) {
        reportedPhase = p;
        onPhaseChangeRef.current?.(p);
      }
    };

    const launchPart = (part, now) => {
      if (partLaunched[part]) return;
      partLaunched[part] = true;
      reportPhase(part + 1);
      const list = partTasks[part];

      for (let i = 0; i < cursors.length; i += 1) {
        const c = cursors[i];
        if (c.part !== part) continue;
        c.state = 'enter';
        c.stateStart = now + c.localIdx * ENTRY_STAGGER_MS;
        c.fromX = c.spawnX;
        c.fromY = c.spawnY;

        // Glide directly toward the distributed target zone of this part (zero corner clumping)
        const anchorTask = list.length ? list[c.localIdx % list.length] : null;
        if (anchorTask) {
          const offsetAngle = (c.localIdx / CURSORS_PER_PART) * Math.PI * 2;
          c.targetX = clamp(anchorTask.x + anchorTask.w * 0.5 + Math.cos(offsetAngle) * 28, 36, width - 36);
          c.targetY = clamp(anchorTask.y + anchorTask.h * 0.5 + Math.sin(offsetAngle) * 22, 44, height - 44);
        } else {
          c.targetX = clamp(width * 0.5 + (c.spawnX - width * 0.5) * 0.65, 36, width - 36);
          c.targetY = clamp(height * 0.5 + (c.spawnY - height * 0.5) * 0.65, 44, height - 44);
        }
        c.alpha = 0;
        c.scale = 0.6;
      }
    };

    const partCompletionRatio = (part) => {
      const list = partTasks[part];
      if (!list.length) return 1;
      let done = 0;
      for (let i = 0; i < list.length; i += 1) {
        if (list[i].done) done += 1;
      }
      return done / list.length;
    };

    const pickNearestTaskForPart = (cursor) => {
      const list = partTasks[cursor.part];
      let best = null;
      let bestDist = Infinity;
      for (let i = 0; i < list.length; i += 1) {
        const t = list[i];
        if (t.claimed || t.done) continue;
        const d = Math.hypot(t.x - cursor.x, t.y - cursor.y);
        if (d < bestDist) {
          bestDist = d;
          best = t;
        }
      }
      return best;
    };

    const pickDistributedHelperTask = (cursor) => {
      const list = partTasks[cursor.part];
      if (!list.length) return null;
      const activeList = list.filter((t) => !t.done && t.claimed);
      if (activeList.length) {
        return activeList[cursor.localIdx % activeList.length];
      }
      const remaining = list.filter((t) => !t.done);
      if (remaining.length) {
        return remaining[cursor.localIdx % remaining.length];
      }
      return null;
    };

    const assignTravel = (c, task, now) => {
      task.claimed = true;
      c.task = task;
      c.helperTask = null;
      c.state = 'travel';
      c.fromX = c.x;
      c.fromY = c.y;
      c.targetX = task.x;
      c.targetY = task.kind === 'text' ? task.y + task.h * 0.5 : task.y;
      const dx = c.targetX - c.fromX;
      const dy = c.targetY - c.fromY;
      const dist = Math.hypot(dx, dy);
      const len = Math.max(1, dist);
      const perpOffset = clamp(dist * 0.22, 22, 92) * (c.id % 2 === 0 ? 1 : -1);
      c.ctrlX = (c.fromX + c.targetX) * 0.5 + (-dy / len) * perpOffset;
      c.ctrlY = (c.fromY + c.targetY) * 0.5 + (dx / len) * perpOffset;
      c.taskStart = now;
      c.taskDuration = clamp(dist * 0.58, 380, 660);
    };

    const finishRun = () => {
      if (finished) return;
      finished = true;
      restoreAllElements(container);
      ctx.clearRect(0, 0, width, height);
      reportPhase(0);
      onCompleteRef.current?.();
    };

    launchPart(0, startTs);

    const frame = (ts) => {
      if (finished) return;
      const dt = Math.min(0.04, Math.max(0.001, (ts - prevTs) / 1000));
      prevTs = ts;
      const elapsed = ts - startTs;
      const helperDamp = 1 - Math.exp(-5.5 * dt);

      ctx.clearRect(0, 0, width, height);

      // Launch overlapping waves cleanly at ~82% completion or deliberate fallback times
      if (!partLaunched[1] && (partCompletionRatio(0) >= PART1_TRIGGER_RATIO || elapsed >= PART1_FALLBACK_MS)) {
        launchPart(1, ts);
      }
      if (!partLaunched[2] && (partCompletionRatio(1) >= PART2_TRIGGER_RATIO || elapsed >= PART2_FALLBACK_MS)) {
        launchPart(2, ts);
      }

      // Independent graceful exit per squad once its part completes
      for (let p = 0; p < PARTS; p += 1) {
        if (partLaunched[p] && !partExiting[p] && partCompletionRatio(p) >= 1) {
          partExiting[p] = true;
          for (let i = 0; i < cursors.length; i += 1) {
            const c = cursors[i];
            if (c.part !== p) continue;
            const arc = chooseExitArc(c, width, height);
            c.state = 'exit';
            c.task = null;
            c.helperTask = null;
            c.isCrosshair = false;
            c.fromX = c.x;
            c.fromY = c.y;
            c.exitX = arc.exitX;
            c.exitY = arc.exitY;
            c.exitCtrlX = arc.exitCtrlX;
            c.exitCtrlY = arc.exitCtrlY;
            c.exitStart = ts + c.localIdx * 9;
          }
        }
      }

      // 2. Draw active task overlays + smoothly fading wireframe ghosts
      let anyGhostAlive = false;
      for (let i = 0; i < tasks.length; i += 1) {
        const task = tasks[i];
        if (task.done) {
          const fadeDur = task.kind === 'rect' || task.kind === 'media' ? WIRE_FADE_MS : LINE_FADE_MS;
          const fadeElapsed = ts - task.fadeStart;
          if (fadeElapsed < fadeDur) {
            anyGhostAlive = true;
            const ghostAlpha = 1 - easeOutCubic(fadeElapsed / fadeDur);
            drawTaskOverlay(ctx, task, 1, ghostAlpha, width, height);
          }
        } else if (task.claimed && task.progress > 0) {
          drawTaskOverlay(ctx, task, task.progress, 1, width, height);
        }
      }

      // 3. Update all 60 cursors
      for (let i = 0; i < cursors.length; i += 1) {
        const c = cursors[i];
        if (c.state === 'dormant' || c.state === 'gone') continue;

        c.isCrosshair = false;

        if (c.state === 'enter') {
          const raw = (ts - c.stateStart) / ENTRY_DURATION_MS;
          if (raw < 0) continue;
          const t = easeInOutCubic(raw);
          c.x = c.fromX + (c.targetX - c.fromX) * t;
          c.y = c.fromY + (c.targetY - c.fromY) * t;
          c.alpha = clamp(raw * 1.35, 0, 1);
          c.scale = 0.6 + 0.4 * t;
          if (raw >= 1) {
            c.alpha = 1;
            c.scale = 1;
            c.state = 'idle';
          }
        }

        if (c.state === 'idle') {
          const next = pickNearestTaskForPart(c);
          if (next) {
            assignTravel(c, next, ts);
          } else {
            const activeTarget = pickDistributedHelperTask(c);
            if (activeTarget) {
              c.state = 'helper';
              c.helperTask = activeTarget;
            }
          }
        }

        if (c.state === 'travel' && c.task) {
          const raw = (ts - c.taskStart) / Math.max(1, c.taskDuration);
          const t = easeInOutCubic(raw);
          c.x = quadBezier(c.fromX, c.ctrlX, c.targetX, t);
          c.y = quadBezier(c.fromY, c.ctrlY, c.targetY, t);
          if (raw >= 1) {
            c.state = 'build';
            c.taskStart = ts;
            const kindBase =
              c.task.kind === 'media'
                ? 1220
                : c.task.kind === 'text'
                  ? 1020
                  : c.task.kind === 'line'
                    ? 860
                    : 920;
            const step = c.task.kind === 'media' ? 55 : c.task.kind === 'line' ? 40 : 45;
            c.taskDuration = kindBase + (c.id % 5) * step;
          }
        }

        if (c.state === 'build' && c.task) {
          const task = c.task;
          const raw = (ts - c.taskStart) / Math.max(1, c.taskDuration);
          const t = easeInOutCubic(raw);
          task.progress = t;

          if (task.kind === 'rect' || task.kind === 'media') {
            c.isCrosshair = true;
            const curW = Math.max(2, task.w * t);
            const curH = Math.max(2, task.h * t);
            c.x = task.x + curW;
            c.y = task.y + curH;

            task.node.dataset.swarmBuilt = 'true';
            task.node.style.opacity = smoothstep(0.06, 0.84, t).toFixed(3);
            const rightPct = (100 - t * 100).toFixed(2);
            const bottomPct = (100 - t * 100).toFixed(2);
            task.node.style.clipPath = `inset(0 ${rightPct}% ${bottomPct}% 0 round 4px)`;
          } else if (task.kind === 'line') {
            const isVertical = task.h > task.w;
            c.x = isVertical ? task.x : task.x + task.w * t;
            c.y = isVertical ? task.y + task.h * t : task.y;

            task.node.dataset.swarmBuilt = 'true';
            task.node.style.opacity = '1';
            const rem = (100 - t * 100).toFixed(2);
            task.node.style.clipPath = isVertical
              ? `inset(0 0 ${rem}% 0)`
              : `inset(0 ${rem}% 0 0)`;
          } else if (task.kind === 'text') {
            c.x = task.x + task.w * t;
            c.y = task.y + task.h * 0.52;

            task.node.dataset.swarmBuilt = 'true';
            task.node.style.opacity = smoothstep(0.04, 0.34, t).toFixed(3);
            const rightPct = (100 - t * 100).toFixed(2);
            task.node.style.clipPath = `inset(0 ${rightPct}% 0 0)`;
          }

          if (raw >= 1) {
            task.done = true;
            task.progress = 1;
            task.fadeStart = ts;
            task.node.dataset.swarmBuilt = 'true';
            task.node.style.opacity = '1';
            task.node.style.clipPath = '';
            c.task = null;
            c.state = 'idle';
          }
        }

        if (c.state === 'helper') {
          const next = pickNearestTaskForPart(c);
          if (next) {
            assignTravel(c, next, ts);
          } else {
            if (!c.helperTask || c.helperTask.done) {
              c.helperTask = pickDistributedHelperTask(c);
            }
            const ht = c.helperTask;
            if (ht) {
              const p = ht.progress > 0 ? ht.progress : 0.25;
              const w = ht.w * p;
              const h = ht.h * p;
              let gx = ht.x;
              let gy = ht.y;
              if (ht.kind === 'line') {
                const isVertical = ht.h > ht.w;
                gx = isVertical ? ht.x + ((c.localIdx % 3) - 1) * 7 : ht.x + w * 0.5;
                gy = isVertical ? ht.y + h * 0.5 : ht.y + ((c.localIdx % 3) - 1) * 7;
              } else if (c.helperRole === 0) {
                gx = ht.x;
                gy = ht.y;
              } else if (c.helperRole === 1) {
                gx = ht.x + w;
                gy = ht.y;
              } else if (c.helperRole === 2) {
                gx = ht.x;
                gy = ht.y + h;
              } else {
                gx = ht.x + w * 0.5 + Math.sin(elapsed * 0.0038 + c.localIdx) * Math.min(20, ht.w * 0.14);
                gy = ht.y + h * 0.5 + Math.cos(elapsed * 0.0032 + c.localIdx) * Math.min(14, ht.h * 0.16);
              }
              c.x += (gx - c.x) * helperDamp;
              c.y += (gy - c.y) * helperDamp;
              if (ht.kind === 'rect' || ht.kind === 'media') {
                c.isCrosshair = c.helperRole === 1 || c.helperRole === 2;
              }
            }
          }
        }

        if (c.state === 'exit') {
          const raw = (ts - c.exitStart) / EXIT_DURATION_MS;
          if (raw >= 1) {
            c.state = 'gone';
            continue;
          }
          if (raw > 0) {
            const ep = easeInCubic(raw);
            c.x = quadBezier(c.fromX, c.exitCtrlX, c.exitX, ep);
            c.y = quadBezier(c.fromY, c.exitCtrlY, c.exitY, ep);
            c.alpha = 1 - ep;
            c.scale = 1 - 0.28 * ep;
          }
        }

        if (c.isCrosshair) {
          drawCrosshair(ctx, c.x, c.y, c.accent ? '#ff5a37' : '#f4f3ef', c.alpha, c.scale);
        } else {
          drawPointer(ctx, c.x, c.y, c.fill, c.stroke, c.alpha, c.scale);
        }

        if (c.named) {
          drawNamePill(
            ctx,
            c.x,
            c.y,
            c.named.label,
            c.named.bg,
            c.named.fg,
            c.named.border,
            c.alpha,
          );
        }
      }

      // Check exit completion per part
      for (let p = 0; p < PARTS; p += 1) {
        if (partExiting[p] && !partExitDone[p]) {
          const startIdx = p * CURSORS_PER_PART;
          let allGone = true;
          for (let j = startIdx; j < startIdx + CURSORS_PER_PART; j += 1) {
            if (cursors[j].state !== 'gone') {
              allGone = false;
              break;
            }
          }
          if (allGone) partExitDone[p] = true;
        }
      }

      if (partExitDone[0] && partExitDone[1] && partExitDone[2] && !anyGhostAlive) {
        finishRun();
        return;
      }

      rafId = window.requestAnimationFrame(frame);
    };

    rafId = window.requestAnimationFrame(frame);

    return () => {
      finished = true;
      window.cancelAnimationFrame(rafId);
      ctx.clearRect(0, 0, width, height);
      restoreAllElements(container);
      onPhaseChangeRef.current?.(0);
    };
  }, [containerRef, runId, active, activeAgent]);

  return (
    <canvas
      ref={canvasRef}
      className="mos-dom-swarm-canvas"
      aria-hidden="true"
    />
  );
}
