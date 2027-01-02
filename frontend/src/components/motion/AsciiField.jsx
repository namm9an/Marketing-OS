import { useEffect, useRef } from 'react';

const INTRO = 2.4;
const IDLE_AFTER = 1800;

const VERT = `#version 300 es
in vec2 aPos;
out vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}
`;

const HEAD = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 o;
`;

const COPY = `${HEAD}
uniform sampler2D uTexture;
void main() { o = texture(uTexture, vUv); }`;

const BLUR = `${HEAD}
uniform sampler2D uTexture;
uniform vec2 uDelta;
void main() {
  vec4 c = texture(uTexture, vUv) * 0.1633;
  vec2 d = uDelta;
  c += (texture(uTexture, vUv - d) + texture(uTexture, vUv + d)) * 0.1531; d += uDelta;
  c += (texture(uTexture, vUv - d) + texture(uTexture, vUv + d)) * 0.12245; d += uDelta;
  c += (texture(uTexture, vUv - d) + texture(uTexture, vUv + d)) * 0.0918; d += uDelta;
  c += (texture(uTexture, vUv - d) + texture(uTexture, vUv + d)) * 0.051;
  o = c;
}`;

const PAINT = `${HEAD}
uniform sampler2D uLow, uPrev;
uniform vec2 uTexel;
uniform vec4 uFrom, uTo;
uniform float uPush;
uniform vec3 uFade;
uniform vec2 uVel;
vec2 segment(vec2 p, vec2 a, vec2 b) {
  vec2 pa = p - a, ba = b - a;
  float h = clamp(dot(pa, ba) / max(dot(ba, ba), 1e-6), 0.0, 1.0);
  return vec2(length(pa - ba * h), h);
}
void main() {
  vec2 s = segment(gl_FragCoord.xy, uFrom.xy, uTo.xy);
  vec2 rw = mix(uFrom.zw, uTo.zw, s.y);
  float d = (1.0 - smoothstep(-0.01, max(rw.x, 1e-4), s.x)) * step(1e-4, rw.x);
  vec2 push = (0.5 - texture(uLow, vUv).xy) * uPush;
  vec4 data = texture(uPrev, vUv + push * uTexel);
  data.xy -= 0.5;
  vec4 delta = (uFade.xxyz - 1.0) * data;
  delta += vec4(uVel * d, rw.yy * d);
  delta.zw = sign(delta.zw) * max(vec2(0.004), abs(delta.zw));
  data += delta;
  data.xy += 0.5;
  o = clamp(data, 0.0, 1.0);
}`;

const FRAG = `#version 300 es
precision highp float;
uniform vec2 uRes;
uniform vec2 uCssRes;
uniform vec2 uCell;
uniform float uTime;
uniform sampler2D uPaint;
uniform sampler2D uLow;
uniform sampler2D uAtlas;
uniform sampler2D uFlowerMask;
uniform float uHasMask;
uniform float uCount;
uniform vec3 uC0;
uniform vec3 uC1;
uniform vec3 uC2;
out vec4 outColor;

const vec2 IMG_SIZE = vec2(2048.0, 1080.0);
const vec3 BG_COLOR = vec3(9.0 / 255.0, 9.0 / 255.0, 11.0 / 255.0);

float hash(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x),
    u.y
  );
}

float fbm(vec2 p) {
  float v = 0.0, a = 0.5;
  for (int i = 0; i < 4; i++) {
    v += a * noise(p);
    p *= 2.02;
    a *= 0.5;
  }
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

float sampleFlowerPresence(vec2 screenUv) {
  vec2 iuv = computeImageUv(screenUv, uCssRes);
  if (iuv.x < 0.0 || iuv.x > 1.0 || iuv.y < 0.0 || iuv.y > 1.0) return 0.0;
  vec3 c = texture(uFlowerMask, iuv).rgb;
  return length(c - BG_COLOR);
}

void main() {
  vec2 fc = vec2(gl_FragCoord.x, uRes.y - gl_FragCoord.y);
  vec2 cell = floor(fc / uCell);
  vec2 local = fract(fc / uCell);
  vec2 centre = (cell + 0.5) * uCell / uRes;
  vec2 uv = vec2(centre.x, 1.0 - centre.y);

  vec4 paint = texture(uPaint, uv);
  float weight = (paint.z + paint.w) * 0.5;
  float reveal = smoothstep(0.003, 0.05, weight);
  if (reveal < 0.02) discard;

  // Exclude the Iris flower silhouette smoothly with a ~10px breathing halo
  float voidMask = 1.0;
  if (uHasMask > 0.5) {
    vec2 pad = vec2(10.0) / max(vec2(1.0), uCssRes);
    float fp = sampleFlowerPresence(centre);
    fp = max(fp, sampleFlowerPresence(centre + vec2(pad.x, pad.y)));
    fp = max(fp, sampleFlowerPresence(centre + vec2(-pad.x, pad.y)));
    fp = max(fp, sampleFlowerPresence(centre + vec2(pad.x, -pad.y)));
    fp = max(fp, sampleFlowerPresence(centre + vec2(-pad.x, -pad.y)));
    voidMask = 1.0 - smoothstep(0.025, 0.14, fp);
    if (voidMask < 0.02) discard;
  }

  vec4 low = texture(uLow, uv);
  vec2 flow = (0.5 - low.xy) * 2.0 * (low.z + low.w) * 0.5;
  float age = clamp(low.z - low.w, 0.0, 1.0);

  vec2 q = (centre - flow * vec2(0.08, -0.08)) * vec2(uRes.x / max(1.0, uRes.y), 1.0) * 2.8;
  float light = fbm(q + vec2(uTime * 0.04, -uTime * 0.03) + age * 0.8 + fbm(q * 1.4 - uTime * 0.02));
  light = smoothstep(0.2, 0.85, light);

  float tick = floor(uTime * 1.5 + hash(cell) * 7.0);
  float jitter = hash(cell + tick * 17.31) - 0.5;
  float blank = step(hash(cell * 1.7 + tick * 3.13), 0.24);
  float level = clamp(light * 0.8 + reveal * 0.35 + jitter * 0.3, 0.0, 0.999);
  float glyph = texture(uAtlas, vec2((floor(level * uCount) + local.x) / uCount, local.y)).a;

  vec3 ink = mix(uC0, uC1, smoothstep(0.2, 0.6, level));
  ink = mix(ink, uC2, smoothstep(0.65, 0.95, level));
  float a = glyph * (1.0 - blank) * reveal * voidMask * (0.20 + 0.44 * light);
  outColor = vec4(ink * a, a);
}
`;

function hexToVec(hex) {
  const h = hex.replace('#', '');
  const full = h.length === 3 ? [...h].map((c) => c + c).join('') : h;
  const n = parseInt(full, 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

function loadImageWithFallback(webpUrl, jpgUrl) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => resolve(img);
    img.onerror = () => {
      if (!jpgUrl || img.src.endsWith(jpgUrl)) {
        reject(new Error(`Failed to load ${webpUrl}`));
        return;
      }
      img.src = jpgUrl;
    };
    img.src = webpUrl;
  });
}

/**
 * Lusion ScreenPaint WebGL2 micro-ASCII fluid field tailored for Assay's Hero negative space:
 * - Fine micro-glyph cells (`cell = 6` default) rendered in monospace at 2x atlas supersampling
 * - Silhouette-aware exclusion mask (`maskImageUrl`) so glyphs hug the Iris petals cleanly
 *   without ever drawing over the flower or creating a hard rectangular box boundary
 * - Harmonized obsidian / burnt-copper / vermilion / bone palette
 * - Sleeps at 0% CPU/GPU offscreen via IntersectionObserver; disabled under reduced motion
 */
export function AsciiField({
  colors = ['#542d21', '#d93817', '#ebe7dd'],
  characters = ' .:-+x*#%@',
  cell = 6,
  wander = true,
  sweep = true,
  font = 'ui-monospace, SFMono-Regular, Menlo, monospace',
  maskImageUrl = '/assets/editorial/hero-iris-base.webp',
  maskFallbackUrl = '/assets/editorial/hero-iris-base.jpg',
  className = '',
}) {
  const ref = useRef(null);
  const [c0, c1, c2] = colors;

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return undefined;
    const gl = canvas.getContext('webgl2', { premultipliedAlpha: true, antialias: false });
    if (!gl || gl.isContextLost()) return undefined;
    const hasFloatColor =
      gl.getExtension('EXT_color_buffer_float') || gl.getExtension('EXT_color_buffer_half_float');
    if (!hasFloatColor) return undefined;

    const compile = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      return sh;
    };
    const vs = compile(gl.VERTEX_SHADER, VERT);
    const shaders = [vs];
    const program = (src) => {
      const fs = compile(gl.FRAGMENT_SHADER, src);
      shaders.push(fs);
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.bindAttribLocation(prog, 0, 'aPos');
      gl.linkProgram(prog);
      const u = {};
      const n = gl.getProgramParameter(prog, gl.ACTIVE_UNIFORMS);
      for (let k = 0; k < n; k += 1) {
        const info = gl.getActiveUniform(prog, k);
        if (info) u[info.name] = gl.getUniformLocation(prog, info.name);
      }
      return { p: prog, u };
    };
    const P = { copy: program(COPY), blur: program(BLUR), paint: program(PAINT), text: program(FRAG) };

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

    gl.useProgram(P.text.p);
    gl.uniform1f(P.text.u.uCount, characters.length);
    gl.uniform3f(P.text.u.uC0, ...hexToVec(c0));
    gl.uniform3f(P.text.u.uC1, ...hexToVec(c1));
    gl.uniform3f(P.text.u.uC2, ...hexToVec(c2));
    gl.uniform1f(P.text.u.uHasMask, 0);

    const made = [];
    const target = (w, h) => {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
      const fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      gl.viewport(0, 0, w, h);
      gl.clearColor(0.5, 0.5, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      const t = { tex, fbo, w, h };
      made.push(t);
      return t;
    };
    const freeTargets = () => {
      made.forEach((t) => {
        gl.deleteTexture(t.tex);
        gl.deleteFramebuffer(t.fbo);
      });
      made.length = 0;
    };
    const draw = (dest) => {
      if (dest) {
        gl.viewport(0, 0, dest.w, dest.h);
        gl.bindFramebuffer(gl.FRAMEBUFFER, dest.fbo);
      } else {
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      }
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    };
    const bind = (unit, tex) => {
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, tex);
      return unit;
    };

    const atlas = gl.createTexture();
    const flowerMaskTex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, flowerMaskTex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(
      gl.TEXTURE_2D,
      0,
      gl.RGBA,
      1,
      1,
      0,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      new Uint8Array([9, 9, 11, 255]),
    );

    let W = 1;
    let H = 1;
    let curr = null;
    let prevT = null;
    let low = null;
    let lowTmp = null;
    let hasMask = false;

    const brush = { x: 0, y: 0, px: 0, py: 0 };
    const from = [0, 0, 0, 0];
    const to = [0, 0, 0, 0];
    const vel = [0, 0];
    let lifted = true;
    let idle = 0;
    let source = '';

    const resize = () => {
      W = Math.max(1, canvas.clientWidth);
      H = Math.max(1, canvas.clientHeight);
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      gl.useProgram(P.text.p);
      gl.uniform2f(P.text.u.uRes, canvas.width, canvas.height);
      gl.uniform2f(P.text.u.uCssRes, W, H);
      gl.uniform2f(P.text.u.uCell, cell * dpr, cell * 1.6 * dpr);

      const cw = Math.max(8, Math.round(cell * dpr * 2));
      const ch = Math.max(12, Math.round(cell * 1.6 * dpr * 2));
      const strip = document.createElement('canvas');
      strip.width = cw * characters.length;
      strip.height = ch;
      const sctx = strip.getContext('2d');
      if (sctx) {
        sctx.fillStyle = '#fff';
        sctx.font = `500 ${ch * 0.64}px ${font}`;
        sctx.textAlign = 'center';
        sctx.textBaseline = 'middle';
        [...characters].forEach((chGlyph, k) => sctx.fillText(chGlyph, k * cw + cw / 2, ch / 2));
      }
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
      gl.bindTexture(gl.TEXTURE_2D, atlas);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, strip);

      freeTargets();
      curr = target(Math.max(16, Math.round(W / 4)), Math.max(16, Math.round(H / 4)));
      prevT = target(curr.w, curr.h);
      low = target(Math.max(8, Math.round(W / 8)), Math.max(8, Math.round(H / 8)));
      lowTmp = target(low.w, low.h);
      vel[0] = 0;
      vel[1] = 0;
      lifted = true;
    };

    const step = (dt, down, least, linger) => {
      if (!curr || !prevT || !low || !lowTmp) return;
      const f = dt * 60;
      const moved = Math.hypot(brush.x - brush.px, brush.y - brush.py);
      idle = moved > 0.5 ? 0 : idle + dt;
      // Tighter, refined fluid brush radius matching micro-ASCII scale
      let radius = down ? Math.max(40 * Math.min(moved / 80, 1), least) : 0;
      radius = (radius / H) * curr.h;
      const fade = Math.min(Math.max((idle - 0.25) * 2, 0), 1);
      const keep = 1 / linger;

      from[0] = to[0];
      from[1] = to[1];
      from[2] = to[2];
      from[3] = to[3];
      to[0] = (brush.x / W) * curr.w;
      to[1] = (1 - brush.y / H) * curr.h;
      to[2] = radius;
      to[3] = 1;
      if (lifted && down) {
        from[0] = to[0];
        from[1] = to[1];
        from[2] = to[2];
        from[3] = to[3];
        lifted = false;
      }
      if (!down) lifted = true;

      const damp = Math.pow(0.8, f);
      vel[0] = vel[0] * damp + (to[0] - from[0]) * dt * 0.8;
      vel[1] = vel[1] * damp + (to[1] - from[1]) * dt * 0.8;
      brush.px = brush.x;
      brush.py = brush.y;

      [curr, prevT] = [prevT, curr];
      gl.disable(gl.BLEND);
      gl.useProgram(P.paint.p);
      const u = P.paint.u;
      gl.uniform1i(u.uPrev, bind(0, prevT.tex));
      gl.uniform1i(u.uLow, bind(1, low.tex));
      gl.uniform2f(u.uTexel, 1 / curr.w, 1 / curr.h);
      gl.uniform4f(u.uFrom, from[0], from[1], from[2], from[3]);
      gl.uniform4f(u.uTo, to[0], to[1], to[2], to[3]);
      gl.uniform1f(u.uPush, 18);
      gl.uniform3f(
        u.uFade,
        Math.pow(0.96 - fade * 0.06, f),
        Math.pow(0.92 - fade * 0.1, f * keep),
        Math.pow(0.75 - fade * 0.1, f * keep),
      );
      gl.uniform2f(u.uVel, vel[0], vel[1]);
      draw(curr);

      gl.useProgram(P.copy.p);
      gl.uniform1i(P.copy.u.uTexture, bind(0, curr.tex));
      draw(low);

      gl.useProgram(P.blur.p);
      for (let k = 0; k < 2; k += 1) {
        gl.uniform1i(P.blur.u.uTexture, bind(0, low.tex));
        gl.uniform2f(P.blur.u.uDelta, 1 / low.w, 0);
        draw(lowTmp);
        gl.uniform1i(P.blur.u.uTexture, bind(0, lowTmp.tex));
        gl.uniform2f(P.blur.u.uDelta, 0, 1 / low.h);
        draw(low);
      }
    };

    const show = (t) => {
      if (!curr || !low) return;
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      gl.useProgram(P.text.p);
      gl.uniform1f(P.text.u.uTime, t);
      gl.uniform1f(P.text.u.uHasMask, hasMask ? 1 : 0);
      gl.uniform1i(P.text.u.uPaint, bind(0, curr.tex));
      gl.uniform1i(P.text.u.uLow, bind(1, low.tex));
      gl.uniform1i(P.text.u.uAtlas, bind(2, atlas));
      gl.uniform1i(P.text.u.uFlowerMask, bind(3, flowerMaskTex));
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    };

    let dead = false;
    let raf = 0;
    let running = false;
    let visible = false;
    let busyUntil = 0;
    let last = performance.now();
    let start = -1;

    const pointer = { x: 0, y: 0, on: false, movedAt: -Infinity };
    const auto = { level: 0 };

    const frame = (now) => {
      const dt = Math.min(1 / 20, Math.max(1 / 240, (now - last) / 1000));
      last = now;
      if (start < 0) start = now;
      const t = (now - start) / 1000;

      let down = false;
      let least = 0;
      let linger = 1;
      let next = '';
      const active = pointer.on && now - pointer.movedAt < IDLE_AFTER;
      const isNarrow = W <= 860;

      if (active) {
        brush.x = pointer.x;
        brush.y = pointer.y;
        down = true;
        least = 14;
        linger = 1.65;
        next = 'mouse';
      } else if (sweep && t < INTRO) {
        const k = t / INTRO;
        const e = 1 - (1 - k) ** 2;
        if (isNarrow) {
          brush.x = W * (-0.05 + 1.1 * e);
          brush.y = H * (0.56 + 0.06 * Math.sin(k * Math.PI * 2));
        } else {
          brush.x = W * (-0.04 + 0.54 * e);
          brush.y = H * (0.34 + 0.08 * Math.sin(k * Math.PI * 2));
        }
        down = t > 0.05;
        least = 20;
        linger = 2.6;
        next = 'sweep';
      } else if (wander) {
        auto.level += ((now - pointer.movedAt > IDLE_AFTER ? 1 : 0) - auto.level) * (1 - Math.exp(-dt * 0.8));
        const tw = t * 2.2;
        if (isNarrow) {
          brush.x = W * (0.5 + 0.36 * Math.sin(tw * 0.21) * Math.cos(tw * 0.07));
          brush.y = H * (0.58 + 0.16 * Math.sin(tw * 0.29 + 1.3));
        } else {
          // Confine gentle idle drift to the open obsidian void beside the Iris
          brush.x = W * (0.25 + 0.19 * Math.sin(tw * 0.21) * Math.cos(tw * 0.07));
          brush.y = H * (0.42 + 0.24 * Math.sin(tw * 0.29 + 1.3));
        }
        down = auto.level > 0.05;
        least = 18 * auto.level;
        linger = 2.6;
        next = 'wander';
      }

      if (active) auto.level = 0;
      if (next !== source) {
        lifted = true;
        brush.px = brush.x;
        brush.py = brush.y;
        source = next;
      }
      if (down) busyUntil = now + 3000;

      if (now < busyUntil) {
        step(dt, down, least, linger);
        show(t);
      } else {
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
      }

      if (visible && (now < busyUntil || (wander && !active) || (sweep && t < INTRO))) {
        raf = window.requestAnimationFrame(frame);
      } else {
        running = false;
      }
    };

    const wake = () => {
      if (running || !visible || dead) return;
      running = true;
      last = performance.now();
      raf = window.requestAnimationFrame(frame);
    };

    resize();
    document.fonts?.ready.then(() => {
      if (!dead) resize();
    });

    if (maskImageUrl) {
      loadImageWithFallback(maskImageUrl, maskFallbackUrl)
        .then((img) => {
          if (dead) return;
          gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
          gl.bindTexture(gl.TEXTURE_2D, flowerMaskTex);
          gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
          hasMask = true;
          wake();
        })
        .catch(() => {
          // Graceful fallback without flower mask
        });
    }

    const ro = new ResizeObserver(() => {
      resize();
      wake();
    });
    ro.observe(canvas);

    const move = (e) => {
      if (e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      const r = canvas.getBoundingClientRect();
      pointer.x = e.clientX - r.left;
      pointer.y = e.clientY - r.top;
      pointer.on = pointer.x >= 0 && pointer.y >= 0 && pointer.x <= r.width && pointer.y <= r.height;
      pointer.movedAt = performance.now();
      if (pointer.on) wake();
    };
    const leave = () => {
      pointer.on = false;
    };
    window.addEventListener('pointermove', move, { passive: true });
    document.addEventListener('pointerleave', leave);

    const io = new IntersectionObserver(([entry]) => {
      visible = Boolean(entry?.isIntersecting);
      if (visible) {
        wake();
      } else {
        window.cancelAnimationFrame(raf);
        running = false;
      }
    });
    io.observe(canvas);

    return () => {
      dead = true;
      window.cancelAnimationFrame(raf);
      ro.disconnect();
      io.disconnect();
      window.removeEventListener('pointermove', move);
      document.removeEventListener('pointerleave', leave);
      freeTargets();
      gl.deleteTexture(atlas);
      gl.deleteTexture(flowerMaskTex);
      gl.deleteBuffer(buf);
      gl.deleteVertexArray(vao);
      Object.values(P).forEach((prog) => gl.deleteProgram(prog.p));
      shaders.forEach((sh) => gl.deleteShader(sh));
    };
  }, [c0, c1, c2, characters, cell, wander, sweep, font, maskImageUrl, maskFallbackUrl]);

  return <canvas ref={ref} aria-hidden="true" className={className} />;
}

export default AsciiField;
