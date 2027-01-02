import { useEffect, useRef, useState } from 'react';

const MASK_W = 320;
const MASK_H = 180;
const MAX_STAMPS = 28;
const STAMP_LIFE = 1.05;

const VERT_SRC = `#version 300 es
precision highp float;
const vec2 POS[3] = vec2[3](
  vec2(-1.0, -1.0),
  vec2( 3.0, -1.0),
  vec2(-1.0,  3.0)
);
out vec2 vUv;
void main() {
  vec2 p = POS[gl_VertexID];
  vUv = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  gl_Position = vec4(p, 0.0, 1.0);
}
`;

const FRAG_SRC = `#version 300 es
precision highp float;

in vec2 vUv;
out vec4 outColor;

uniform sampler2D uBaseTex;
uniform sampler2D uRevealTex;
uniform sampler2D uMaskTex;
uniform vec2 uRes;
uniform vec2 uCursor;
uniform float uCursorActive;
uniform float uTime;

const vec2 IMG_SIZE = vec2(2048.0, 1080.0);
const vec3 BG_COLOR = vec3(9.0 / 255.0, 9.0 / 255.0, 11.0 / 255.0);
const vec3 BONE_RIM = vec3(244.0 / 255.0, 243.0 / 255.0, 239.0 / 255.0);
const vec3 VERMILION_RIM = vec3(217.0 / 255.0, 56.0 / 255.0, 23.0 / 255.0);

float hash21(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}

float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  float a = hash21(i);
  float b = hash21(i + vec2(1.0, 0.0));
  float c = hash21(i + vec2(0.0, 1.0));
  float d = hash21(i + vec2(1.0, 1.0));
  return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm2(vec2 p) {
  float v = 0.0;
  v += 0.65 * vnoise(p);
  v += 0.35 * vnoise(p * 2.13 + vec2(7.3, -4.1));
  return v;
}

vec2 computeImageUv(vec2 screenUv, vec2 res) {
  vec2 px = screenUv * res;
  if (res.x <= 860.0) {
    float scale = res.x / 1280.0;
    vec2 disp = IMG_SIZE * scale;
    float x0 = res.x * 0.5 - disp.x * 0.675;
    float y0 = res.y * 0.08;
    return (px - vec2(x0, y0)) / disp;
  }
  float scale = min(res.x / IMG_SIZE.x, res.y / IMG_SIZE.y);
  vec2 disp = IMG_SIZE * scale;
  float aspect = res.x / max(1.0, res.y);
  float nudgeFrac = smoothstep(1.78, 1.55, aspect) * 0.028;
  float x0 = res.x - disp.x + res.x * nudgeFrac;
  float y0 = res.y - disp.y;
  return (px - vec2(x0, y0)) / disp;
}

vec3 sampleBounded(sampler2D tex, vec2 uv) {
  if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) {
    return BG_COLOR;
  }
  return texture(tex, uv).rgb;
}

void main() {
  vec2 imgUv = computeImageUv(vUv, uRes);

  float rawMask = texture(uMaskTex, vUv).r;
  float aspect = uRes.x / max(1.0, uRes.y);
  vec2 noiseCoord = vec2(vUv.x * aspect, vUv.y) * 6.4;
  float n1 = fbm2(noiseCoord + vec2(uTime * 0.34, -uTime * 0.26));
  float n2 = fbm2(noiseCoord * 1.45 + vec2(-uTime * 0.22, uTime * 0.31) + 5.2);

  // Organic liquid metaball edge threshold
  float organicPerturb = (n1 - 0.5) * 0.34 * smoothstep(0.02, 0.26, rawMask);
  float field = rawMask + organicPerturb;
  float reveal = smoothstep(0.30, 0.43, field);

  // Thin liquid frontier refraction & optical rim
  float rim = smoothstep(0.24, 0.365, field) * (1.0 - smoothstep(0.365, 0.50, field));
  vec2 refrOffset = vec2(n1 - 0.5, n2 - 0.5) * rim * 0.007;

  vec3 baseCol = sampleBounded(uBaseTex, imgUv + refrOffset * 0.55);
  vec3 xrayCol = sampleBounded(uRevealTex, imgUv - refrOffset * 0.55);

  float basePresence = smoothstep(0.02, 0.16, length(baseCol - BG_COLOR));
  float xrayPresence = smoothstep(0.02, 0.16, length(xrayCol - BG_COLOR));
  float presence = max(basePresence, xrayPresence);

  // Restrained directional metallic foil shimmer keyed to cursor position
  vec2 delta = (vUv - uCursor) * vec2(aspect, 1.0);
  float lightDist = exp(-dot(delta, delta) * 3.8);
  float foilShimmer = 1.0 + uCursorActive * (0.045 * lightDist) * basePresence * (1.0 - reveal);
  vec3 litBase = BG_COLOR + (baseCol - BG_COLOR) * foilShimmer;

  vec3 col = mix(litBase, xrayCol, reveal);

  // Delicate bone-white + surgical vermilion optical scan hairline along the liquid edge on the flower
  vec3 rimTint = mix(BONE_RIM, VERMILION_RIM, smoothstep(0.35, 0.72, n2));
  col += rimTint * rim * presence * 0.24;

  outColor = vec4(col, 1.0);
}
`;

function compileShader(gl, type, source) {
  const shader = gl.createShader(type);
  if (!shader) return null;
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    gl.deleteShader(shader);
    return null;
  }
  return shader;
}

function createProgram(gl, vertSrc, fragSrc) {
  const vs = compileShader(gl, gl.VERTEX_SHADER, vertSrc);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fragSrc);
  if (!vs || !fs) {
    if (vs) gl.deleteShader(vs);
    if (fs) gl.deleteShader(fs);
    return null;
  }
  const prog = gl.createProgram();
  if (!prog) {
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return null;
  }
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    gl.deleteProgram(prog);
    return null;
  }
  return prog;
}

function configureTexture(gl, unit, tex) {
  gl.activeTexture(gl.TEXTURE0 + unit);
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
}

function loadImageWithFallback(webpUrl, jpgUrl) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => resolve(img);
    img.onerror = () => {
      if (img.src.endsWith(jpgUrl)) {
        reject(new Error(`Failed to load ${jpgUrl}`));
        return;
      }
      img.src = jpgUrl;
    };
    img.src = webpUrl;
  });
}

/**
 * WebGL2 organic liquid-blob cursor reveal for the Hero Iris (Option B):
 * - Base layer: 2048x1080 Krea-enhanced metallic foil Iris on pure #09090b
 * - Reveal layer: 100% pixel-locked forensic bone-white X-Ray + Swiss calibration reticle
 * - Zero stretching on any viewport via strict aspect-preserving GLSL UV framing
 * - Sleeps at 0% CPU/GPU offscreen via IntersectionObserver; static fallback under reduced motion
 */
export function HeroFluidRevealCanvas({ containerRef }) {
  const canvasRef = useRef(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return undefined;

    const reducedMq = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null;
    if (reducedMq?.matches) return undefined;

    const gl = canvas.getContext('webgl2', {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: 'high-performance',
      preserveDrawingBuffer: false,
    });
    if (!gl) return undefined;

    const program = createProgram(gl, VERT_SRC, FRAG_SRC);
    if (!program) return undefined;

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);

    const baseTex = gl.createTexture();
    const revealTex = gl.createTexture();
    const maskTex = gl.createTexture();

    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    configureTexture(gl, 0, baseTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([9, 9, 11, 255]));

    configureTexture(gl, 1, revealTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([9, 9, 11, 255]));

    const maskCanvas = document.createElement('canvas');
    maskCanvas.width = MASK_W;
    maskCanvas.height = MASK_H;
    const maskCtx = maskCanvas.getContext('2d', { alpha: false });
    if (!maskCtx) {
      gl.deleteTexture(baseTex);
      gl.deleteTexture(revealTex);
      gl.deleteTexture(maskTex);
      gl.deleteVertexArray(vao);
      gl.deleteProgram(program);
      return undefined;
    }
    maskCtx.fillStyle = '#000';
    maskCtx.fillRect(0, 0, MASK_W, MASK_H);

    configureTexture(gl, 2, maskTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, maskCanvas);

    const uBaseLoc = gl.getUniformLocation(program, 'uBaseTex');
    const uRevealLoc = gl.getUniformLocation(program, 'uRevealTex');
    const uMaskLoc = gl.getUniformLocation(program, 'uMaskTex');
    const uResLoc = gl.getUniformLocation(program, 'uRes');
    const uCursorLoc = gl.getUniformLocation(program, 'uCursor');
    const uCursorActiveLoc = gl.getUniformLocation(program, 'uCursorActive');
    const uTimeLoc = gl.getUniformLocation(program, 'uTime');

    gl.useProgram(program);
    gl.uniform1i(uBaseLoc, 0);
    gl.uniform1i(uRevealLoc, 1);
    gl.uniform1i(uMaskLoc, 2);

    let disposed = false;
    let texturesLoaded = false;
    let visible = true;
    let rafId = 0;
    let lastNow = 0;
    let elapsed = 0;
    let cssW = 1;
    let cssH = 1;

    // Fluid cursor state & trailing metaball stamp buffer
    const stamps = [];
    const pointer = {
      inside: false,
      tx: 0.68,
      ty: 0.5,
      x: 0.68,
      y: 0.5,
      lastStampX: -10,
      lastStampY: -10,
      activeStrength: 0,
    };

    function resize() {
      const rect = canvas.getBoundingClientRect();
      cssW = Math.max(1, rect.width);
      cssH = Math.max(1, rect.height);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.round(cssW * dpr);
      const h = Math.round(cssH * dpr);
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      gl.viewport(0, 0, w, h);
    }

    function pushStamp(nx, ny, speed) {
      const speedBoost = Math.min(0.055, speed * 0.45);
      stamps.push({
        x: nx,
        y: ny,
        r: 0.115 + speedBoost,
        age: 0,
        life: STAMP_LIFE,
      });
      if (stamps.length > MAX_STAMPS) {
        stamps.shift();
      }
    }

    function updatePointerFromClient(clientX, clientY) {
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const inBounds =
        clientX >= rect.left &&
        clientX <= rect.right &&
        clientY >= rect.top &&
        clientY <= rect.bottom;
      pointer.inside = inBounds;
      if (!inBounds) return;

      const nx = (clientX - rect.left) / rect.width;
      const ny = (clientY - rect.top) / rect.height;
      const dx = nx - pointer.tx;
      const dy = ny - pointer.ty;
      const speed = Math.hypot(dx, dy);

      pointer.tx = nx;
      pointer.ty = ny;

      if (pointer.activeStrength < 0.05) {
        pointer.x = nx;
        pointer.y = ny;
      }

      const distFromLast = Math.hypot(nx - pointer.lastStampX, ny - pointer.lastStampY);
      if (distFromLast > 0.016) {
        pushStamp(nx, ny, speed);
        pointer.lastStampX = nx;
        pointer.lastStampY = ny;
      }
    }

    function onPointerMove(e) {
      if (e.pointerType && e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      updatePointerFromClient(e.clientX, e.clientY);
    }

    function onPointerLeave() {
      pointer.inside = false;
    }

    function onTouchMove(e) {
      const touch = e.touches?.[0];
      if (!touch) return;
      updatePointerFromClient(touch.clientX, touch.clientY);
    }

    function onTouchEnd() {
      pointer.inside = false;
    }

    function drawMask(dt) {
      const follow = 1 - Math.exp(-dt * 14.0);
      pointer.x += (pointer.tx - pointer.x) * follow;
      pointer.y += (pointer.ty - pointer.y) * follow;

      const targetStrength = pointer.inside ? 1 : 0;
      const strengthLerp = 1 - Math.exp(-dt * (pointer.inside ? 10.0 : 4.2));
      pointer.activeStrength += (targetStrength - pointer.activeStrength) * strengthLerp;

      maskCtx.globalCompositeOperation = 'source-over';
      maskCtx.fillStyle = '#000';
      maskCtx.fillRect(0, 0, MASK_W, MASK_H);

      maskCtx.globalCompositeOperation = 'lighter';
      const minDim = Math.min(MASK_W, MASK_H);

      // Trailing fluid stamps that decay smoothly behind cursor movement
      for (let i = stamps.length - 1; i >= 0; i -= 1) {
        const s = stamps[i];
        s.age += dt;
        if (s.age >= s.life) {
          stamps.splice(i, 1);
          continue;
        }
        const t = 1 - s.age / s.life;
        const eased = t * t * (3 - 2 * t);
        const radius = Math.max(4, s.r * minDim * (0.58 + 0.42 * eased));
        const cx = s.x * MASK_W;
        const cy = s.y * MASK_H;
        const grad = maskCtx.createRadialGradient(cx, cy, 0, cx, cy, radius);
        grad.addColorStop(0, `rgba(255, 255, 255, ${(0.78 * eased).toFixed(3)})`);
        grad.addColorStop(0.55, `rgba(255, 255, 255, ${(0.34 * eased).toFixed(3)})`);
        grad.addColorStop(1, 'rgba(255, 255, 255, 0)');
        maskCtx.fillStyle = grad;
        maskCtx.beginPath();
        maskCtx.arc(cx, cy, radius, 0, Math.PI * 2);
        maskCtx.fill();
      }

      // Active softly breathing inspection pool directly under stationary/moving cursor
      if (pointer.activeStrength > 0.01) {
        const breath = 1 + Math.sin(elapsed * 2.4) * 0.045;
        const radius = 0.21 * minDim * breath * (0.72 + 0.28 * pointer.activeStrength);
        const cx = pointer.x * MASK_W;
        const cy = pointer.y * MASK_H;
        const grad = maskCtx.createRadialGradient(cx, cy, 0, cx, cy, radius);
        grad.addColorStop(0, `rgba(255, 255, 255, ${(0.95 * pointer.activeStrength).toFixed(3)})`);
        grad.addColorStop(0.52, `rgba(255, 255, 255, ${(0.48 * pointer.activeStrength).toFixed(3)})`);
        grad.addColorStop(1, 'rgba(255, 255, 255, 0)');
        maskCtx.fillStyle = grad;
        maskCtx.beginPath();
        maskCtx.arc(cx, cy, radius, 0, Math.PI * 2);
        maskCtx.fill();
      }

      gl.activeTexture(gl.TEXTURE2);
      gl.bindTexture(gl.TEXTURE_2D, maskTex);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, maskCanvas);
    }

    function render(now) {
      rafId = 0;
      if (disposed || !visible || !texturesLoaded) return;

      const dt = lastNow ? Math.min(0.05, Math.max(0.001, (now - lastNow) / 1000)) : 0.016;
      lastNow = now;
      elapsed += dt;

      drawMask(dt);

      gl.useProgram(program);
      gl.uniform2f(uResLoc, cssW, cssH);
      gl.uniform2f(uCursorLoc, pointer.x, pointer.y);
      gl.uniform1f(uCursorActiveLoc, pointer.activeStrength);
      gl.uniform1f(uTimeLoc, elapsed);

      gl.bindVertexArray(vao);
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      rafId = window.requestAnimationFrame(render);
    }

    function startLoop() {
      if (!rafId && visible && texturesLoaded && !disposed) {
        lastNow = 0;
        rafId = window.requestAnimationFrame(render);
      }
    }

    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(canvas);

    const observeTarget = containerRef?.current || canvas;
    const io = new IntersectionObserver(
      (entries) => {
        visible = Boolean(entries[0]?.isIntersecting);
        if (visible) {
          startLoop();
        } else if (rafId) {
          window.cancelAnimationFrame(rafId);
          rafId = 0;
        }
      },
      { threshold: 0.01 },
    );
    io.observe(observeTarget);

    window.addEventListener('pointermove', onPointerMove, { passive: true });
    document.addEventListener('pointerleave', onPointerLeave, { passive: true });
    observeTarget.addEventListener('touchmove', onTouchMove, { passive: true });
    observeTarget.addEventListener('touchend', onTouchEnd, { passive: true });

    Promise.all([
      loadImageWithFallback('/assets/editorial/hero-iris-base.webp', '/assets/editorial/hero-iris-base.jpg'),
      loadImageWithFallback('/assets/editorial/hero-iris-xray.webp', '/assets/editorial/hero-iris-xray.jpg'),
    ])
      .then(([baseImg, xrayImg]) => {
        if (disposed) return;
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
        configureTexture(gl, 0, baseTex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, baseImg);

        configureTexture(gl, 1, revealTex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, xrayImg);

        texturesLoaded = true;
        setReady(true);
        startLoop();
      })
      .catch(() => {
        // Fallback <picture> remains visible cleanly on load failure
      });

    return () => {
      disposed = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      ro.disconnect();
      io.disconnect();
      window.removeEventListener('pointermove', onPointerMove);
      document.removeEventListener('pointerleave', onPointerLeave);
      observeTarget.removeEventListener('touchmove', onTouchMove);
      observeTarget.removeEventListener('touchend', onTouchEnd);
      gl.deleteTexture(baseTex);
      gl.deleteTexture(revealTex);
      gl.deleteTexture(maskTex);
      gl.deleteVertexArray(vao);
      gl.deleteProgram(program);
    };
  }, [containerRef]);

  return (
    <div className="mos-hero-fluid-wrap">
      <picture className="mos-hero-fluid-fallback-pic">
        <source srcSet="/assets/editorial/hero-iris-base.webp" type="image/webp" />
        <img
          src="/assets/editorial/hero-iris-base.jpg"
          alt="Copperplate botanical iris engraving in burnt vermilion, copper, champagne gold, and silver foil emerging from pure obsidian shadow"
          className="mos-hero-fluid-fallback"
          width="2048"
          height="1080"
          fetchPriority="high"
          decoding="async"
        />
      </picture>
      <canvas
        ref={canvasRef}
        className={`mos-hero-fluid-canvas${ready ? ' is-ready' : ''}`}
        aria-hidden="true"
      />
    </div>
  );
}
