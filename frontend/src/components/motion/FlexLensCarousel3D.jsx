import { useEffect, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { ArrakisRevealHeading } from './ArrakisRevealHeading';
import './flexLensCarousel3D.css';

// 10 unique curated photographs (2 editorial frames per specialist) with varied editorial widths
// matching the continuous gallery rhythm in the Flex Carousel reference video.
const CAROUSEL_CARDS = [
  {
    id: 'branding-monolith',
    specialist: 'Branding',
    widthFactor: 0.92,
    imageWebp: '/assets/editorial/carousel-01.webp',
    imageJpg: '/assets/editorial/carousel-01.jpg',
    alt: 'Balanced charred stone monolith poised on an edge under a single gallery light shaft',
  },
  {
    id: 'pr-press-scrum',
    specialist: 'PR & Policy',
    widthFactor: 1.08,
    imageWebp: '/assets/editorial/carousel-02.webp',
    imageJpg: '/assets/editorial/carousel-02.jpg',
    alt: 'Over-the-shoulder view of a spokesperson in warm rim light facing raised phones and broadcast microphones',
  },
  {
    id: 'social-mesh-skywalk',
    specialist: 'Social Community',
    widthFactor: 0.88,
    imageWebp: '/assets/editorial/carousel-03.webp',
    imageJpg: '/assets/editorial/carousel-03.jpg',
    alt: 'Silhouetted pedestrians crossing overhead seen from below through a dark steel mesh grid',
  },
  {
    id: 'product-craft-grid',
    specialist: 'Product Marketing',
    widthFactor: 1.14,
    imageWebp: '/assets/editorial/carousel-04.webp',
    imageJpg: '/assets/editorial/carousel-04.jpg',
    alt: 'Hands shaping dark leather with a hammer in motion blur atop a calibrated cutting mat grid',
  },
  {
    id: 'events-amber-gallery',
    specialist: 'Field Events',
    widthFactor: 1.04,
    imageWebp: '/assets/editorial/carousel-05.webp',
    imageJpg: '/assets/editorial/carousel-05.jpg',
    alt: 'Guests striding in motion through a nocturnal warm-lit exhibition gallery with coffered ceilings',
  },
  {
    id: 'branding-sunset-panes',
    specialist: 'Branding',
    widthFactor: 0.90,
    imageWebp: '/assets/editorial/carousel-06.webp',
    imageJpg: '/assets/editorial/carousel-06.jpg',
    alt: 'Modernist chair beside an acrylic table illuminated by twin golden window light panes in a dark room',
  },
  {
    id: 'pr-editorial-dossiers',
    specialist: 'PR & Policy',
    widthFactor: 1.06,
    imageWebp: '/assets/editorial/carousel-07.webp',
    imageJpg: '/assets/editorial/carousel-07.jpg',
    alt: 'Overhead dark desk with manila folders, dense printed drafts, pen, and coffee cup mid-review',
  },
  {
    id: 'social-aerial-crowd',
    specialist: 'Social Community',
    widthFactor: 0.94,
    imageWebp: '/assets/editorial/carousel-08.webp',
    imageJpg: '/assets/editorial/carousel-08.jpg',
    alt: 'Aerial warm monochrome long-exposure photograph of pedestrians crossing in fluid motion',
  },
  {
    id: 'product-studio-proofs',
    specialist: 'Product Marketing',
    widthFactor: 1.12,
    imageWebp: '/assets/editorial/carousel-09.webp',
    imageJpg: '/assets/editorial/carousel-09.jpg',
    alt: 'Black-and-white architectural studio desk with pinned proofs, reference books, and drafting lamps',
  },
  {
    id: 'events-oculus-forum',
    specialist: 'Field Events',
    widthFactor: 1.10,
    imageWebp: '/assets/editorial/carousel-10.webp',
    imageJpg: '/assets/editorial/carousel-10.jpg',
    alt: 'Monumental concentric circular stone amphitheater crowned by a glowing oculus with a lone figure at center',
  },
];

// PASS 1: Sharp crisp editorial cards rendered into offscreen WebGLRenderTarget with aspect-correct cover UVs
const CARD_VS = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const CARD_FS = /* glsl */ `
  precision highp float;

  uniform sampler2D uTex;
  uniform vec2 uCardPx;
  uniform vec2 uTexSize;
  uniform float uRadius;
  uniform float uAlpha;

  varying vec2 vUv;

  float roundedBoxSdf(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
  }

  void main() {
    vec2 px = (vUv - 0.5) * uCardPx;
    float sdf = roundedBoxSdf(px, uCardPx * 0.5, uRadius);
    float mask = 1.0 - smoothstep(-1.0, 0.85, sdf);
    if (mask <= 0.002) discard;

    // Aspect-correct object-fit: cover mapping so varied card widths never stretch photos
    float cardAspect = uCardPx.x / max(1.0, uCardPx.y);
    float texAspect = uTexSize.x / max(1.0, uTexSize.y);
    vec2 coverUv = vUv;
    if (cardAspect > texAspect) {
      float scale = texAspect / cardAspect;
      coverUv.y = (vUv.y - 0.5) * scale + 0.5;
    } else {
      float scale = cardAspect / texAspect;
      coverUv.x = (vUv.x - 0.5) * scale + 0.5;
    }

    vec3 col = texture2D(uTex, clamp(coverUv, 0.001, 0.999)).rgb;

    // Razor-thin architectural hairline edge on every sharp card
    float border = smoothstep(-1.8, -0.6, sdf) * (1.0 - smoothstep(-0.6, 0.4, sdf));
    col = mix(col, vec3(0.957, 0.953, 0.937), border * 0.16);

    gl_FragColor = vec4(col, mask * uAlpha);
  }
`;

// PASS 2: Invisible Optical Glass Lens — S-Curve Ribbon Motion + Outer-Edge Black-Dots Grain Dispersion
// Center & inner cards stay 100% razor-sharp; far left & right exiting edges break into crisp 1px stipple grain.
const LENS_VS = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

const LENS_FS = /* glsl */ `
  precision highp float;

  uniform sampler2D uStripTex;
  uniform vec2 uResolution;
  uniform float uDpr;
  uniform float uLensStrength;
  uniform vec2 uLoupe;
  uniform float uVelocity;
  uniform float uTime;

  varying vec2 vUv;

  float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
  }

  vec2 hash22(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * vec3(0.1031, 0.1030, 0.0973));
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.xx + p3.yz) * p3.zy);
  }

  vec4 sampleStrip(vec2 uv) {
    if (uv.x <= 0.001 || uv.x >= 0.999 || uv.y <= 0.001 || uv.y >= 0.999) {
      return vec4(0.0);
    }
    return texture2D(uStripTex, uv);
  }

  void main() {
    vec2 p = vUv - 0.5;
    float s = uLensStrength;

    // Subtle damped cursor loupe drift
    vec2 lp = p - uLoupe * (0.042 * s);
    float absX = abs(lp.x);
    float sgnX = lp.x >= 0.0 ? 1.0 : -1.0;

    // 1) Keep the exact silky Flex S-curve ribbon motion (left curls down, right sweeps up)
    float wing = clamp((absX - 0.19) / 0.31, 0.0, 1.0);
    float wingEase = wing * wing * (3.0 - 2.0 * wing);
    float wingCurl = pow(wing, 1.75);

    float gentleArch = sin(lp.x * 3.14159265 * 1.18) * 0.055;
    float sCurveY = sgnX * wingCurl * 0.205 + gentleArch;

    float refractX = -sgnX * wingCurl * 0.058;
    float yZoom = 1.0 + wingCurl * 0.24 * s;
    float yTwist = sgnX * wingEase * 0.16 * lp.y * s;
    float velFlex = clamp(uVelocity, -3.5, 3.5) * 0.008 * wing * s;

    vec2 baseUv = vec2(
      vUv.x + (refractX + yTwist + velFlex) * s,
      0.5 + (p.y - sCurveY * s) * yZoom
    );

    // 2) Crisp fine black-dots grain dispersion strictly at the far left & right ends (Ref 03 / uploaded crop)
    //    Center and inner cards stay 100% razor sharp with zero grain or blur.
    float endZone = smoothstep(0.31, 0.495, abs(p.x)) * s;

    if (endZone <= 0.002) {
      vec4 crisp = sampleStrip(baseUv);
      if (crisp.a <= 0.004) discard;
      gl_FragColor = crisp;
      return;
    }

    // Fine 1px-1.25px screen-locked grain lattice (crisp particulate sand, never chunky blocks)
    vec2 pxCell = floor(gl_FragCoord.xy / max(1.0, uDpr * 0.85));
    vec2 rnd = hash22(pxCell);
    float scatter = pow(endZone, 1.45);

    // Spray particles outward horizontally + gently vertically past the card border
    vec2 grainOffset = vec2(
      (rnd.x - 0.5) * scatter * 0.115 - sgnX * pow(rnd.y, 1.55) * scatter * 0.095,
      (rnd.y - 0.5) * scatter * 0.11
    );

    vec4 samp = sampleStrip(baseUv + grainOffset);
    if (samp.a <= 0.004) discard;

    // High-frequency black-dot stipple dissolution:
    // Near the start of the exit zone, crisp fine black dots pepper into the image;
    // toward the outer edge, sparse particles survive before vanishing cleanly into #09090b obsidian.
    vec3 obsidian = vec3(0.035, 0.035, 0.043);
    float speckNoise = hash12(pxCell * 1.17 + vec2(37.1, 19.7));
    float dotDropNoise = hash12(pxCell * 1.31 + vec2(11.3, 83.9));

    // Crisp black dot specks peppered across the exiting image edge
    float blackDotDensity = smoothstep(0.0, 0.72, endZone) * 0.78;
    float isBlackDot = step(1.0 - blackDotDensity, speckNoise);
    vec3 col = mix(samp.rgb, obsidian, isBlackDot);

    // Stochastic stipple alpha cutoff so particles genuinely scatter into the obsidian background
    float keepGrain = step(pow(endZone, 1.12) * 1.04, dotDropNoise);
    float alpha = samp.a * mix(1.0, keepGrain, smoothstep(0.02, 0.24, endZone));

    // Hard boundary safety taper on the last 1.5% of the viewport width
    alpha *= 1.0 - smoothstep(0.485, 0.50, abs(p.x));

    if (alpha <= 0.004) discard;
    gl_FragColor = vec4(col, alpha);
  }
`;

function easeOutQuint(t) {
  const u = 1 - Math.max(0, Math.min(1, t));
  return 1 - u * u * u * u * u;
}

function easeInOutCubic(t) {
  const x = Math.max(0, Math.min(1, t));
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
}

function stepSpring(current, velocity, target, stiffness, damping, dt) {
  let x = current;
  let v = velocity;
  const steps = Math.max(1, Math.ceil(dt / 0.008));
  const h = dt / steps;
  for (let s = 0; s < steps; s += 1) {
    const a = (target - x) * stiffness - v * damping;
    v += a * h;
    x += v * h;
  }
  return [x, v];
}

/**
 * Screen 2 · Flex Glass-Lens S-Curve Carousel (`#agents`).
 * - Endless horizontal row of 10 curated editorial photographs bending through an invisible optical glass lens
 * - Smooth S-curve ribbon bend with 5-band chromatic prism light dispersion along the curved edges
 * - Zero dithering, zero grain, zero blur mud: razor-sharp imagery throughout
 * - Toggleable `Snap` (spring snap to center) and `Smooth` (free inertial silk glide) modes below
 * - Click-to-focus zoom (siblings part, glass bend melts away, focused card grows flat & crisp)
 */
export function FlexLensCarousel3D() {
  const stageRef = useRef(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [focusedIndex, setFocusedIndex] = useState(null);
  const [scrollMode, setScrollMode] = useState('snap'); // 'snap' | 'smooth'
  const [fallbackMode, setFallbackMode] = useState(false);

  const activeIndexRef = useRef(0);
  const focusedIndexRef = useRef(null);
  const scrollModeRef = useRef('snap');
  const hoverStageRef = useRef(false);
  const apiRef = useRef({
    goTo: () => {},
    focus: () => {},
    unfocus: () => {},
    setMode: () => {},
  });

  useEffect(() => {
    activeIndexRef.current = activeIndex;
  }, [activeIndex]);

  useEffect(() => {
    focusedIndexRef.current = focusedIndex;
  }, [focusedIndex]);

  useEffect(() => {
    scrollModeRef.current = scrollMode;
    apiRef.current.setMode(scrollMode);
  }, [scrollMode]);

  const activeCard = CAROUSEL_CARDS[focusedIndex ?? activeIndex] || CAROUSEL_CARDS[0];
  const displayIndex = String((focusedIndex ?? activeIndex) + 1).padStart(2, '0');
  const displayTotal = String(CAROUSEL_CARDS.length).padStart(2, '0');

  // Escape exits Focus Zoom cleanly
  useEffect(() => {
    if (focusedIndex === null) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        apiRef.current.unfocus();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [focusedIndex]);

  // Imperative Three.js two-pass Optical Glass Lens pipeline (React 19 StrictMode safe)
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || fallbackMode) return undefined;

    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({
        alpha: true,
        antialias: true,
        powerPreference: 'high-performance',
      });
    } catch {
      setFallbackMode(true);
      return undefined;
    }

    const canvas = renderer.domElement;
    canvas.className = 'mos-flex-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    stage.appendChild(canvas);

    // PASS 1 scene: sharp orthographic card strip in pixel coordinates
    const stripScene = new THREE.Scene();
    const stripCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 10);
    stripCam.position.z = 5;

    const stripRT = new THREE.WebGLRenderTarget(1, 1, {
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      format: THREE.RGBAFormat,
      type: THREE.UnsignedByteType,
      depthBuffer: false,
      stencilBuffer: false,
    });

    // PASS 2 scene: fullscreen optical glass lens composite
    const postScene = new THREE.Scene();
    const postCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const postGeom = new THREE.PlaneGeometry(2, 2);
    const resolutionVec = new THREE.Vector2(1440, 620);
    const loupeVec = new THREE.Vector2(0, 0);

    const lensMat = new THREE.ShaderMaterial({
      vertexShader: LENS_VS,
      fragmentShader: LENS_FS,
      transparent: true,
      depthTest: false,
      depthWrite: false,
      uniforms: {
        uStripTex: { value: stripRT.texture },
        uResolution: { value: resolutionVec },
        uDpr: { value: 1.0 },
        uLensStrength: { value: 1.0 },
        uLoupe: { value: loupeVec },
        uVelocity: { value: 0 },
        uTime: { value: 0 },
      },
    });
    const postQuad = new THREE.Mesh(postGeom, lensMat);
    postScene.add(postQuad);

    const cardGeom = new THREE.PlaneGeometry(1, 1);
    const placeholderTex = new THREE.DataTexture(new Uint8Array([16, 17, 21, 255]), 1, 1);
    placeholderTex.needsUpdate = true;

    const loadedTextures = [];
    const cardMaterials = [];
    const cardMeshes = [];
    const count = CAROUSEL_CARDS.length;
    let disposed = false;

    CAROUSEL_CARDS.forEach((card) => {
      const mat = new THREE.ShaderMaterial({
        vertexShader: CARD_VS,
        fragmentShader: CARD_FS,
        transparent: true,
        depthTest: false,
        depthWrite: false,
        uniforms: {
          uTex: { value: placeholderTex },
          uCardPx: { value: new THREE.Vector2(360, 320) },
          uTexSize: { value: new THREE.Vector2(1200, 960) },
          uRadius: { value: 6.0 },
          uAlpha: { value: 1.0 },
        },
      });
      cardMaterials.push(mat);

      const mesh = new THREE.Mesh(cardGeom, mat);
      stripScene.add(mesh);
      cardMeshes.push(mesh);

      const img = new Image();
      img.decoding = 'async';
      img.onload = () => {
        if (disposed) return;
        const tex = new THREE.Texture(img);
        tex.colorSpace = THREE.SRGBColorSpace;
        tex.minFilter = THREE.LinearFilter;
        tex.magFilter = THREE.LinearFilter;
        tex.generateMipmaps = false;
        tex.needsUpdate = true;
        loadedTextures.push(tex);
        mat.uniforms.uTex.value = tex;
        mat.uniforms.uTexSize.value.set(img.naturalWidth || 1200, img.naturalHeight || 960);
      };
      img.onerror = () => {
        if (disposed || img.dataset.triedJpg === '1') return;
        img.dataset.triedJpg = '1';
        img.src = card.imageJpg;
      };
      img.src = card.imageWebp;
    });

    const reducedMq = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null;
    const finePointerMq = window.matchMedia?.('(hover: hover) and (pointer: fine)') ?? null;

    let width = 1;
    let height = 1;
    let dpr = 1;
    let inView = true;
    let entered = false;
    let enterStart = -1;
    let rafId = 0;
    let lastNow = -1;
    let elapsed = 0;

    // Continuous strip position measured in card-index units (endless circular wrap)
    let pos = activeIndexRef.current;
    let vel = 0;
    let targetPos = activeIndexRef.current;
    let phase = 'snap'; // 'snap' | 'free' | 'drag' | 'wheel'
    let wheelSnapTimer = 0;

    // Focus Zoom spring
    let focusPos = 0;
    let focusVel = 0;
    let focusTarget = 0;
    let focusCardIdx = -1;

    // Damped cursor loupe drift [-1..1]
    const loupeTarget = { x: 0, y: 0 };
    const loupeCur = { x: 0, y: 0 };

    // Calm idle autoplay (pauses on hover, drag, focus zoom, smooth drag, or reduced motion)
    let autoplayAccum = 0;

    // Drag gesture state
    let dragging = false;
    let activePointerId = null;
    let dragIntent = null;
    let dragStartX = 0;
    let dragStartY = 0;
    let dragStartPos = 0;
    let dragMoved = false;
    let dragSamples = [];

    // Precompute normalized cumulative offsets for varied card widths around the endless loop
    function getLayout() {
      const mobile = width < 768;
      const cardH = Math.round(height * (mobile ? 0.50 : 0.54));
      const gap = mobile ? 12 : 16;
      const widths = CAROUSEL_CARDS.map((c) => Math.round(cardH * c.widthFactor));
      const avgStride = widths.reduce((sum, w) => sum + w + gap, 0) / count;
      return { cardH, gap, widths, avgStride };
    }

    const wrapIndex = (idx) => ((Math.round(idx) % count) + count) % count;

    function circularRel(cardIdx, curPos) {
      let rel = cardIdx - curPos;
      rel = ((rel % count) + count) % count;
      if (rel > count * 0.5) rel -= count;
      return rel;
    }

    function syncActive(idx) {
      const wrapped = wrapIndex(idx);
      if (wrapped !== activeIndexRef.current) {
        activeIndexRef.current = wrapped;
        setActiveIndex(wrapped);
      }
    }

    function goTo(idx) {
      const targetWrapped = wrapIndex(idx);
      let delta = targetWrapped - wrapIndex(pos);
      if (delta > count * 0.5) delta -= count;
      if (delta < -count * 0.5) delta += count;
      phase = 'snap';
      targetPos = Math.round(pos) + delta;
      autoplayAccum = 0;
      syncActive(targetPos);
    }

    function focus(idx) {
      const targetWrapped = wrapIndex(idx);
      let delta = targetWrapped - wrapIndex(pos);
      if (delta > count * 0.5) delta -= count;
      if (delta < -count * 0.5) delta += count;
      phase = 'snap';
      targetPos = Math.round(pos) + delta;
      focusCardIdx = targetWrapped;
      focusTarget = 1;
      autoplayAccum = 0;
      syncActive(targetPos);
      setFocusedIndex(targetWrapped);
    }

    function unfocus() {
      focusTarget = 0;
      autoplayAccum = 0;
      setFocusedIndex(null);
    }

    function setMode(nextMode) {
      autoplayAccum = 0;
      if (nextMode === 'snap' && focusedIndexRef.current === null && !dragging) {
        phase = 'snap';
        targetPos = Math.round(pos);
        syncActive(targetPos);
      } else if (nextMode === 'smooth' && focusedIndexRef.current === null && !dragging) {
        phase = 'free';
        // Subtle immediate silk impulse so the user feels the mode engage right away
        if (Math.abs(vel) < 0.25 && !reducedMq?.matches) {
          vel = 0.58;
        }
      }
    }

    apiRef.current = { goTo, focus, unfocus, setMode };

    function computeStripCenters(curPos, layout, squeeze) {
      // Exact variable-width positioning anchored around the closest card to curPos
      const { widths, gap } = layout;
      const baseIdx = wrapIndex(curPos);
      const frac = circularRel(baseIdx, curPos); // baseIdx - curPos in [-0.5, 0.5]
      const baseStride = widths[baseIdx] * squeeze + gap;
      const centers = new Array(count);
      centers[baseIdx] = frac * baseStride;

      // Walk right half
      let accRight = centers[baseIdx] + widths[baseIdx] * squeeze * 0.5;
      for (let step = 1; step <= Math.floor(count / 2); step += 1) {
        const idx = (baseIdx + step) % count;
        const w = widths[idx] * squeeze;
        accRight += gap + w * 0.5;
        centers[idx] = accRight;
        accRight += w * 0.5;
      }

      // Walk left half
      let accLeft = centers[baseIdx] - widths[baseIdx] * squeeze * 0.5;
      for (let step = 1; step <= Math.ceil(count / 2) - 1; step += 1) {
        const idx = (baseIdx - step + count) % count;
        const w = widths[idx] * squeeze;
        accLeft -= gap + w * 0.5;
        centers[idx] = accLeft;
        accLeft -= w * 0.5;
      }
      return centers;
    }

    function hitTestCard(clientX, clientY) {
      const rect = stage.getBoundingClientRect();
      const x = clientX - rect.left - width * 0.5;
      const y = clientY - rect.top - height * 0.5;
      const layout = getLayout();
      if (Math.abs(y) > layout.cardH * 0.68) return -1;
      const centers = computeStripCenters(pos, layout, 1.0);
      for (let i = 0; i < count; i += 1) {
        if (Math.abs(x - centers[i]) <= layout.widths[i] * 0.52) return i;
      }
      return -1;
    }

    function resize() {
      const rect = stage.getBoundingClientRect();
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      dpr = Math.min(2, window.devicePixelRatio || 1);
      renderer.setPixelRatio(dpr);
      renderer.setSize(width, height, false);
      stripRT.setSize(Math.round(width * dpr), Math.round(height * dpr));
      stripCam.left = -width * 0.5;
      stripCam.right = width * 0.5;
      stripCam.top = height * 0.5;
      stripCam.bottom = -height * 0.5;
      stripCam.updateProjectionMatrix();
      resolutionVec.set(width * dpr, height * dpr);
      lensMat.uniforms.uDpr.value = dpr;
    }

    const ro = new ResizeObserver(resize);
    ro.observe(stage);
    resize();

    function onStagePointerMove(event) {
      if (event.pointerType === 'touch' || !finePointerMq?.matches || reducedMq?.matches) return;
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      loupeTarget.x = ((event.clientX - rect.left) / rect.width - 0.5) * 2.0;
      loupeTarget.y = -(((event.clientY - rect.top) / rect.height - 0.5) * 2.0);
    }

    function onStagePointerLeave() {
      loupeTarget.x = 0;
      loupeTarget.y = 0;
    }

    function onPointerDown(event) {
      if (event.button !== 0 && event.pointerType === 'mouse') return;
      if (focusedIndexRef.current !== null) {
        unfocus();
        return;
      }
      if (dragging) return;
      dragging = true;
      activePointerId = event.pointerId;
      dragIntent = event.pointerType === 'touch' ? null : 'horizontal';
      dragStartX = event.clientX;
      dragStartY = event.clientY;
      dragStartPos = pos;
      dragMoved = false;
      dragSamples = [{ t: performance.now(), x: event.clientX }];
      autoplayAccum = 0;
      if (event.pointerType !== 'touch') {
        stage.setPointerCapture?.(event.pointerId);
      }
    }

    function onWindowPointerMove(event) {
      if (!dragging || event.pointerId !== activePointerId) return;
      const dx = event.clientX - dragStartX;
      const dy = event.clientY - dragStartY;

      if (dragIntent === null) {
        if (Math.abs(dx) >= 10 && Math.abs(dx) > Math.abs(dy)) {
          dragIntent = 'horizontal';
        } else if (Math.abs(dy) >= 10 && Math.abs(dy) >= Math.abs(dx)) {
          dragIntent = 'vertical';
          dragging = false;
          activePointerId = null;
          return;
        } else {
          return;
        }
      }

      if (Math.abs(dx) > 5) dragMoved = true;
      phase = 'drag';
      const { avgStride } = getLayout();
      const prevPos = pos;
      pos = dragStartPos - dx / Math.max(1, avgStride);
      vel = (pos - prevPos) * 45;
      targetPos = pos;

      const now = performance.now();
      dragSamples.push({ t: now, x: event.clientX });
      while (dragSamples.length > 2 && now - dragSamples[0].t > 120) {
        dragSamples.shift();
      }
      syncActive(pos);
    }

    function onWindowPointerUp(event) {
      if (!dragging || event.pointerId !== activePointerId) return;
      dragging = false;
      activePointerId = null;
      if (stage.hasPointerCapture?.(event.pointerId)) {
        stage.releasePointerCapture(event.pointerId);
      }

      if (!dragMoved) {
        const hit = hitTestCard(event.clientX, event.clientY);
        if (hit >= 0) {
          if (hit === wrapIndex(pos)) {
            focus(hit);
          } else {
            goTo(hit);
          }
        }
        return;
      }

      const { avgStride } = getLayout();
      let velIdxPerSec = 0;
      if (dragSamples.length >= 2) {
        const first = dragSamples[0];
        const last = dragSamples[dragSamples.length - 1];
        const dtSec = Math.max(0.016, (last.t - first.t) / 1000);
        velIdxPerSec = -((last.x - first.x) / dtSec) / Math.max(1, avgStride);
      }
      vel = Math.max(-14, Math.min(14, velIdxPerSec));

      if (scrollModeRef.current === 'smooth') {
        phase = 'free';
        targetPos = pos;
      } else {
        const snapped = Math.round(pos + vel * 0.28);
        phase = 'snap';
        targetPos = snapped;
        syncActive(snapped);
      }
    }

    function onWheel(event) {
      // Allow scroll to cleanly close Focus Zoom (Flex Carousel interaction contract)
      if (focusedIndexRef.current !== null) {
        if (Math.abs(event.deltaX) > 8 || Math.abs(event.deltaY) > 18) {
          unfocus();
        }
        return;
      }
      // Intercept horizontal trackpad or Shift+Wheel — never hijack vertical page scroll
      const isHorizontal = Math.abs(event.deltaX) > Math.abs(event.deltaY) * 1.15 || event.shiftKey;
      if (!isHorizontal) return;
      event.preventDefault();

      const deltaPx = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
      const { avgStride } = getLayout();
      const deltaIdx = deltaPx / Math.max(1, avgStride);
      autoplayAccum = 0;

      if (scrollModeRef.current === 'smooth') {
        phase = 'free';
        vel = Math.max(-12, Math.min(12, vel + deltaIdx * 7.5));
      } else {
        phase = 'wheel';
        targetPos += deltaIdx;
        syncActive(targetPos);
        window.clearTimeout(wheelSnapTimer);
        wheelSnapTimer = window.setTimeout(() => {
          phase = 'snap';
          const snapped = Math.round(targetPos);
          targetPos = snapped;
          syncActive(snapped);
        }, 150);
      }
    }

    function onContextLost(event) {
      event.preventDefault();
      setFallbackMode(true);
    }

    canvas.addEventListener('webglcontextlost', onContextLost);
    stage.addEventListener('pointerdown', onPointerDown);
    stage.addEventListener('pointermove', onStagePointerMove, { passive: true });
    stage.addEventListener('pointerleave', onStagePointerLeave);
    window.addEventListener('pointermove', onWindowPointerMove, { passive: true });
    window.addEventListener('pointerup', onWindowPointerUp, { passive: true });
    window.addEventListener('pointercancel', onWindowPointerUp, { passive: true });
    stage.addEventListener('wheel', onWheel, { passive: false });

    const io = new IntersectionObserver(
      (entries) => {
        inView = Boolean(entries[0]?.isIntersecting);
        if (inView && !entered) {
          entered = true;
          enterStart = performance.now();
        }
        if (inView && !rafId && !disposed) {
          lastNow = -1;
          rafId = window.requestAnimationFrame(tick);
        }
      },
      { threshold: 0.06 },
    );
    io.observe(stage);

    function tick(now) {
      rafId = 0;
      if (disposed || !inView) return;

      const dt = lastNow < 0 ? 0.016 : Math.min(0.05, (now - lastNow) / 1000);
      lastNow = now;
      const reduced = Boolean(reducedMq?.matches);

      if (!reduced) {
        elapsed += dt;
      }
      if (enterStart < 0) enterStart = now;
      const enterElapsed = (now - enterStart) / 1000;

      // Damped loupe drift
      const loupeLerp = 1 - Math.exp(-dt * 5.2);
      loupeCur.x += (loupeTarget.x - loupeCur.x) * loupeLerp;
      loupeCur.y += (loupeTarget.y - loupeCur.y) * loupeLerp;
      loupeVec.set(loupeCur.x, loupeCur.y);

      // Calm autoplay in Snap mode (or gentle continuous silk drift in Smooth mode when idle & unhovered)
      if (!reduced && !dragging && !hoverStageRef.current && focusedIndexRef.current === null) {
        if (scrollModeRef.current === 'smooth' && phase === 'free' && Math.abs(vel) < 0.06) {
          pos += dt * 0.24;
          syncActive(pos);
        } else if (scrollModeRef.current === 'snap' && phase === 'snap') {
          autoplayAccum += dt;
          if (autoplayAccum >= 4.4) {
            autoplayAccum = 0;
            targetPos = Math.round(targetPos) + 1;
            syncActive(targetPos);
          }
        }
      }

      // Integrate strip motion: Snap (critically damped spring) vs Smooth (silky exponential friction glide)
      if (reduced) {
        pos = targetPos;
        vel = 0;
      } else if (phase === 'free') {
        pos += vel * dt;
        vel *= Math.exp(-dt * 2.85);
        if (Math.abs(vel) < 0.004) vel = 0;
        targetPos = pos;
        syncActive(pos);
      } else if (phase === 'wheel') {
        [pos, vel] = stepSpring(pos, vel, targetPos, 80, 17.89, dt);
      } else if (phase === 'snap') {
        [pos, vel] = stepSpring(pos, vel, targetPos, 58, 15.2, dt);
      }

      // Focus zoom spring
      if (reduced) {
        focusPos = focusTarget;
        focusVel = 0;
      } else {
        [focusPos, focusVel] = stepSpring(focusPos, focusVel, focusTarget, 66, 16.2, dt);
      }
      const focusEased = easeInOutCubic(focusPos);

      // Subtle velocity-driven card squeeze while moving fast
      const velSqueeze = reduced ? 1.0 : 1.0 - Math.min(0.14, Math.abs(vel) * 0.024) * (1 - focusEased);
      const layout = getLayout();
      const centers = computeStripCenters(pos, layout, velSqueeze);

      // PASS 1: Update crisp card strip transforms
      for (let i = 0; i < count; i += 1) {
        const mesh = cardMeshes[i];
        const mat = cardMaterials[i];
        const rel = circularRel(i, pos);
        const absRel = Math.abs(rel);

        // Staggered Rise entrance (instant fade under reduced motion)
        let riseY = 0;
        let enterAlpha = 1;
        if (reduced) {
          enterAlpha = Math.min(1, enterElapsed / 0.3);
        } else {
          const delay = absRel * 0.07;
          const localT = Math.max(0, Math.min(1, (enterElapsed - delay) / 1.15));
          riseY = -(1 - easeOutQuint(localT)) * height * 0.16;
          enterAlpha = Math.min(1, localT * 1.6);
        }

        let drawW = layout.widths[i] * velSqueeze;
        let drawH = layout.cardH * (1 - (1 - velSqueeze) * 0.45);
        let cx = centers[i];
        let cy = riseY;
        let alpha = enterAlpha;

        // Focus zoom: active card grows clean & flat; siblings part smoothly outward
        if (focusEased > 0.001 && focusCardIdx >= 0) {
          if (i === focusCardIdx) {
            const maxW = width * 0.86;
            const maxH = height * 0.84;
            const aspect = layout.widths[i] / Math.max(1, layout.cardH);
            const targetH = Math.min(maxH, maxW / aspect);
            const targetW = targetH * aspect;
            drawW = drawW * (1 - focusEased) + targetW * focusEased;
            drawH = drawH * (1 - focusEased) + targetH * focusEased;
            cx *= 1 - focusEased;
            cy *= 1 - focusEased;
          } else {
            const dir = cx < 0 ? -1 : 1;
            cx += dir * width * 0.24 * focusEased;
            alpha *= Math.max(0, 1 - focusEased * 1.25);
          }
        }

        const offscreen = Math.abs(cx) > width * 0.85 || alpha <= 0.005;
        mesh.visible = !offscreen;
        if (offscreen) continue;

        mesh.position.set(cx, cy, i === focusCardIdx ? 0.5 : 0);
        mesh.scale.set(drawW, drawH, 1);
        mat.uniforms.uCardPx.value.set(drawW, drawH);
        mat.uniforms.uAlpha.value = alpha;
      }

      renderer.setRenderTarget(stripRT);
      renderer.setClearColor(0x000000, 0);
      renderer.clear();
      renderer.render(stripScene, stripCam);

      // PASS 2: Bend strip through the invisible optical glass lens onto screen
      const baseStrength = reduced ? 0.28 : width < 768 ? 0.62 : 1.0;
      lensMat.uniforms.uLensStrength.value = baseStrength * (1.0 - focusEased);
      lensMat.uniforms.uVelocity.value = vel;
      lensMat.uniforms.uTime.value = elapsed;

      renderer.setRenderTarget(null);
      renderer.setClearColor(0x000000, 0);
      renderer.clear();
      renderer.render(postScene, postCam);

      rafId = window.requestAnimationFrame(tick);
    }

    rafId = window.requestAnimationFrame(tick);

    return () => {
      disposed = true;
      window.clearTimeout(wheelSnapTimer);
      if (rafId) window.cancelAnimationFrame(rafId);
      io.disconnect();
      ro.disconnect();
      canvas.removeEventListener('webglcontextlost', onContextLost);
      stage.removeEventListener('pointerdown', onPointerDown);
      stage.removeEventListener('pointermove', onStagePointerMove);
      stage.removeEventListener('pointerleave', onStagePointerLeave);
      window.removeEventListener('pointermove', onWindowPointerMove);
      window.removeEventListener('pointerup', onWindowPointerUp);
      window.removeEventListener('pointercancel', onWindowPointerUp);
      stage.removeEventListener('wheel', onWheel);

      cardGeom.dispose();
      postGeom.dispose();
      lensMat.dispose();
      stripRT.dispose();
      placeholderTex.dispose();
      loadedTextures.forEach((tex) => tex.dispose());
      cardMaterials.forEach((mat) => mat.dispose());
      renderer.dispose();
      canvas.remove();
    };
  }, [fallbackMode]);

  const fallbackCards = useMemo(() => CAROUSEL_CARDS, []);

  return (
    <section
      id="agents"
      tabIndex={-1}
      className="mos-flex-section"
      aria-labelledby="agents-title"
    >
      <div className="mos-flex-header" string="parallax[]" string-parallax="-0.14">
        <ArrakisRevealHeading
          as="h2"
          id="agents-title"
          text="Five specialists working from one brief"
          className="mos-flex-title"
        />
      </div>

      <div
        ref={stageRef}
        string="parallax[]"
        string-parallax="0.14"
        className={`mos-flex-stage${focusedIndex !== null ? ' is-focused' : ''}${fallbackMode ? ' is-fallback' : ''}`}
        onPointerEnter={() => {
          hoverStageRef.current = true;
        }}
        onPointerLeave={() => {
          hoverStageRef.current = false;
        }}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft') {
            event.preventDefault();
            apiRef.current.goTo(activeIndexRef.current - 1);
          } else if (event.key === 'ArrowRight') {
            event.preventDefault();
            apiRef.current.goTo(activeIndexRef.current + 1);
          } else if (event.key === 'Home') {
            event.preventDefault();
            apiRef.current.goTo(0);
          } else if (event.key === 'End') {
            event.preventDefault();
            apiRef.current.goTo(CAROUSEL_CARDS.length - 1);
          } else if (event.key === 'Enter' || event.key === ' ') {
            if (event.target === stageRef.current) {
              event.preventDefault();
              if (focusedIndexRef.current !== null) apiRef.current.unfocus();
              else apiRef.current.focus(activeIndexRef.current);
            }
          }
        }}
        tabIndex={0}
        role="region"
        aria-roledescription="carousel"
        aria-label="Assay five specialists visual archive"
      >
        {fallbackMode && (
          <div className="mos-flex-fallback-strip">
            {fallbackCards.map((card, idx) => (
              <button
                key={card.id}
                type="button"
                className={`mos-flex-fallback-card${idx === activeIndex ? ' is-active' : ''}`}
                onClick={() => setActiveIndex(idx)}
              >
                <img src={card.imageWebp} alt={card.alt} loading="lazy" />
                <span className="mos-flex-fallback-meta">{card.specialist}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Centered active title + tabular counter + Snap / Smooth mode switch */}
      <div className="mos-flex-footer" string="parallax[]" string-parallax="-0.10">
        <div className="mos-flex-caption" aria-live="polite">
          <span className="mos-flex-specialist">{activeCard.specialist}</span>
          <span className="mos-flex-counter">
            {displayIndex} / {displayTotal}
          </span>
        </div>

        <div
          className="mos-flex-mode-toggle"
          data-mode={scrollMode}
          role="group"
          aria-label="Carousel scroll mode"
        >
          <span className="mos-flex-mode-thumb" aria-hidden="true" />
          <button
            type="button"
            className={`mos-flex-mode-btn${scrollMode === 'snap' ? ' is-active' : ''}`}
            aria-pressed={scrollMode === 'snap'}
            onClick={() => setScrollMode('snap')}
          >
            Snap
          </button>
          <button
            type="button"
            className={`mos-flex-mode-btn${scrollMode === 'smooth' ? ' is-active' : ''}`}
            aria-pressed={scrollMode === 'smooth'}
            onClick={() => setScrollMode('smooth')}
          >
            Smooth
          </button>
        </div>
      </div>
    </section>
  );
}
