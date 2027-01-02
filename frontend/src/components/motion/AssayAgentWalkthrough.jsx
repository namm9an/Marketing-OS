import { useEffect, useRef, useState } from 'react';
import './assayAgentWalkthrough.css';

const MECHANISMS = [
  {
    id: 'ground',
    navLabel: 'GROUND',
    headline: 'One immutable evidence layer',
    body: 'Product specs, brand guidelines, policy rules, and warranty terms live in a read-only SQLite store. Agents retrieve indexed evidence by ID instead of guessing from model weights.',
  },
  {
    id: 'specialise',
    navLabel: 'SPECIALISE',
    headline: 'Five isolated agent namespaces',
    body: 'Each discipline executes as its own LangGraph worker with private scoped memory. Branding positioning never bleeds into PR posture or product specs, preserving distinct channel judgment.',
  },
  {
    id: 'govern',
    navLabel: 'GOVERN',
    headline: 'Policy rules and human authority',
    body: 'A dedicated governance node strips unretrieved citations deterministically, escalates regulatory or low-confidence flags to CMO sign-off, and blocks unratified model prose from writing into durable memory.',
  },
  {
    id: 'synthesise',
    navLabel: 'SYNTHESISE',
    headline: 'Attributed triage and synthesis',
    body: 'Paired specialists surface trade-offs in 2-Agent Triage without merging private memories, while a five-way parallel fan-out compiles one executive digest with every claim bound to database records.',
  },
];

const GROUND_SOURCES = [
  { label: 'Product Specs', status: 'INDEXED', glyph: 'layers' },
  { label: 'Brand Guidelines', status: 'INDEXED', glyph: 'mark' },
  { label: 'FTC Green Guides', status: 'INDEXED', glyph: 'shield' },
  { label: 'Warranty Terms', status: 'INDEXED', glyph: 'doc' },
  { label: 'Venue Constraints', status: 'INDEXED', glyph: 'grid' },
];

const SPECIALIST_LANES = [
  { id: 'branding', label: 'Branding', scope: 'MEM-01' },
  { id: 'pr', label: 'PR & Policy', scope: 'MEM-02' },
  { id: 'social', label: 'Social', scope: 'MEM-03' },
  { id: 'product', label: 'Product', scope: 'MEM-04' },
  { id: 'events', label: 'Field Events', scope: 'MEM-05' },
];

function SourceGlyph({ kind, x, y }) {
  const stroke = '#ffffff';
  if (kind === 'shield') {
    return (
      <path
        d={`M${x} ${y - 6} L${x + 5.5} ${y - 3.5} V${y + 1} C${x + 5.5} ${y + 4.5} ${x + 2.5} ${y + 6.5} ${x} ${y + 7.5} C${x - 2.5} ${y + 6.5} ${x - 5.5} ${y + 4.5} ${x - 5.5} ${y + 1} V${y - 3.5} Z`}
        fill="none"
        stroke={stroke}
        strokeWidth="1.4"
      />
    );
  }
  if (kind === 'layers') {
    return (
      <g stroke={stroke} strokeWidth="1.4" fill="none">
        <polygon points={`${x},${y - 6} ${x + 6},${y - 2.5} ${x},${y + 1} ${x - 6},${y - 2.5}`} />
        <polyline points={`${x - 6},${y + 1.5} ${x},${y + 5} ${x + 6},${y + 1.5}`} />
      </g>
    );
  }
  if (kind === 'doc') {
    return (
      <g stroke={stroke} strokeWidth="1.4" fill="none">
        <rect x={x - 5} y={y - 6} width="10" height="12" rx="1.2" />
        <line x1={x - 2.5} y1={y - 2} x2={x + 2.5} y2={y - 2} />
        <line x1={x - 2.5} y1={y + 2} x2={x + 2.5} y2={y + 2} />
      </g>
    );
  }
  if (kind === 'grid') {
    return (
      <g stroke={stroke} strokeWidth="1.4" fill="none">
        <rect x={x - 5} y={y - 5} width="4" height="4" />
        <rect x={x + 1} y={y - 5} width="4" height="4" />
        <rect x={x - 5} y={y + 1} width="4" height="4" />
        <rect x={x + 1} y={y + 1} width="4" height="4" />
      </g>
    );
  }
  return (
    <polygon
      points={`${x},${y - 5.5} ${x + 5.5},${y} ${x},${y + 5.5} ${x - 5.5},${y}`}
      fill="none"
      stroke={stroke}
      strokeWidth="1.4"
    />
  );
}

/** 1 · GROUND: Isometric 5-source corpus stack in crisp obsidian ink on white stipple */
function GroundPlateDiagram() {
  const rowH = 39;
  const rowGap = 7;
  const totalH = GROUND_SOURCES.length * rowH + (GROUND_SOURCES.length - 1) * rowGap;
  const startY = -totalH / 2;
  const xLeft = -132;
  const barW = 264;

  return (
    <svg
      className="mos-mech-svg"
      viewBox="0 0 560 430"
      role="img"
      aria-label="GROUND: Five verified source documents indexed into one shared corpus"
    >
      {/* Vertical architectural projection guides */}
      <g stroke="rgba(9, 9, 11, 0.16)" strokeWidth="1" strokeDasharray="3 4">
        <line x1="286" y1="22" x2="286" y2="96" />
        <line x1="274" y1="334" x2="274" y2="408" />
        <line x1="72" y1="215" x2="72" y2="384" opacity="0.6" />
        <line x1="488" y1="54" x2="488" y2="215" opacity="0.6" />
      </g>

      <g transform="matrix(0.866, -0.48, 0.866, 0.48, 280, 215)">
        {/* Recessed corpus deck outline */}
        <rect
          x={xLeft - 10}
          y={startY - 10}
          width={barW + 20}
          height={totalH + 20}
          rx="4"
          fill="rgba(9, 9, 11, 0.04)"
          stroke="rgba(9, 9, 11, 0.2)"
          strokeWidth="1"
        />

        {GROUND_SOURCES.map((row, idx) => {
          const ry = startY + idx * (rowH + rowGap);
          const midY = ry + rowH / 2;
          return (
            <g key={row.label}>
              <rect
                x={xLeft}
                y={ry}
                width={barW}
                height={rowH}
                rx="3"
                fill="rgba(255, 255, 255, 0.88)"
                stroke="rgba(9, 9, 11, 0.28)"
                strokeWidth="1"
              />
              <rect
                x={xLeft + 10}
                y={midY - 12}
                width="24"
                height="24"
                rx="4"
                fill="#09090b"
              />
              <SourceGlyph kind={row.glyph} x={xLeft + 22} y={midY} />
              <text
                x={xLeft + 44}
                y={midY + 4}
                fill="#09090b"
                fontSize="12.5"
                fontWeight="500"
                fontFamily="var(--font-display)"
              >
                {row.label}
              </text>
              <circle cx={xLeft + barW - 86} cy={midY} r="2.8" fill="#1a6b43" />
              <text
                x={xLeft + barW - 77}
                y={midY + 4}
                fill="#3d3c38"
                fontSize="11.5"
                fontFamily="var(--font-mono)"
                letterSpacing="0.03em"
              >
                {row.status}
              </text>
            </g>
          );
        })}
      </g>
    </svg>
  );
}

/** 2 · SPECIALISE: 1-to-5 parallel walled-lane fan-out with zero cross-agent leakage */
function SpecialisePlateDiagram() {
  const laneYs = [72, 134, 196, 258, 320];
  const laneH = 44;

  return (
    <svg
      className="mos-mech-svg"
      viewBox="0 0 560 430"
      role="img"
      aria-label="SPECIALISE: Shared corpus fanning into five isolated specialist memory lanes"
    >
      {/* Left vertical Shared Corpus hub */}
      <rect
        x="42"
        y="98"
        width="92"
        height="234"
        rx="4"
        fill="rgba(255, 255, 255, 0.9)"
        stroke="#09090b"
        strokeWidth="1.25"
      />
      <rect x="42" y="98" width="92" height="28" rx="4" fill="#09090b" />
      <text
        x="88"
        y="116"
        textAnchor="middle"
        fill="#ffffff"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.06em"
      >
        CORPUS
      </text>
      <g stroke="rgba(9, 9, 11, 0.24)" strokeWidth="1">
        <line x1="56" y1="154" x2="120" y2="154" />
        <line x1="56" y1="176" x2="112" y2="176" />
        <line x1="56" y1="198" x2="120" y2="198" />
        <line x1="56" y1="220" x2="106" y2="220" />
        <line x1="56" y1="242" x2="118" y2="242" />
        <line x1="56" y1="264" x2="110" y2="264" />
      </g>
      <text
        x="88"
        y="312"
        textAnchor="middle"
        fill="#52504a"
        fontSize="11.5"
        fontFamily="var(--font-mono)"
      >
        READ ONLY
      </text>

      {/* 5 curved fan-out paths + 5 walled horizontal isolation chambers */}
      {SPECIALIST_LANES.map((lane, idx) => {
        const y = laneYs[idx];
        const midY = y + laneH / 2;
        const srcY = 155 + idx * 30;
        const pathD = `M134,${srcY} C178,${srcY} 178,${midY} 226,${midY}`;

        return (
          <g key={lane.id}>
            {/* Static guide + animated dashed flow */}
            <path d={pathD} fill="none" stroke="rgba(9, 9, 11, 0.16)" strokeWidth="1.2" />
            <path
              d={pathD}
              fill="none"
              stroke="#09090b"
              strokeWidth="1.2"
              strokeDasharray="4 6"
              className="mos-mech-dash"
            />
            <circle cx="134" cy={srcY} r="2.8" fill="#09090b" />
            <circle cx="226" cy={midY} r="2.8" fill="#09090b" />

            {/* Solid horizontal isolation wall between chambers */}
            {idx > 0 && (
              <line
                x1="226"
                y1={y - 9}
                x2="516"
                y2={y - 9}
                stroke="rgba(217, 56, 23, 0.42)"
                strokeWidth="1"
                strokeDasharray="3 4"
              />
            )}

            {/* Walled specialist memory chamber */}
            <rect
              x="226"
              y={y}
              width="290"
              height={laneH}
              rx="4"
              fill="rgba(255, 255, 255, 0.9)"
              stroke="rgba(9, 9, 11, 0.34)"
              strokeWidth="1.15"
            />
            <rect x="226" y={y} width="5" height={laneH} rx="2" fill="#09090b" />
            <text
              x="244"
              y={midY + 4}
              fill="#09090b"
              fontSize="13"
              fontWeight="500"
              fontFamily="var(--font-display)"
            >
              {lane.label}
            </text>
            <text
              x="502"
              y={midY + 4}
              textAnchor="end"
              fill="#52504a"
              fontSize="11.5"
              fontFamily="var(--font-mono)"
              letterSpacing="0.04em"
            >
              {lane.scope}
            </text>
          </g>
        );
      })}

      {/* Bottom isolation invariant label */}
      <text
        x="371"
        y="394"
        textAnchor="middle"
        fill="#d93817"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.06em"
      >
        0 CROSS-AGENT LEAKAGE
      </text>
    </svg>
  );
}

/** 3 · GOVERN: Citation audit sieve deflecting unretrieved refs + framed Human Review Padlock Gate */
function GovernPlateDiagram() {
  return (
    <svg
      className="mos-mech-svg"
      viewBox="0 0 560 430"
      role="img"
      aria-label="GOVERN: Citation audit strips unretrieved references and routes FTC claims to a Human Review Gate"
    >
      {/* Left: Draft Claims input stack */}
      <rect
        x="36"
        y="128"
        width="112"
        height="148"
        rx="4"
        fill="rgba(255, 255, 255, 0.9)"
        stroke="#09090b"
        strokeWidth="1.2"
      />
      <text
        x="92"
        y="156"
        textAnchor="middle"
        fill="#09090b"
        fontSize="12"
        fontWeight="500"
        fontFamily="var(--font-mono)"
      >
        DRAFTS
      </text>
      <line x1="50" y1="168" x2="134" y2="168" stroke="rgba(9, 9, 11, 0.16)" strokeWidth="1" />
      <text x="52" y="192" fill="#3d3c38" fontSize="11.5" fontFamily="var(--font-mono)">
        [SRC-01]
      </text>
      <text x="52" y="218" fill="#8a6110" fontSize="11.5" fontFamily="var(--font-mono)">
        [FTC §260]
      </text>
      <text x="52" y="244" fill="#d93817" fontSize="11.5" fontFamily="var(--font-mono)">
        [NO REF]
      </text>

      {/* Incoming claim streams into Audit Sieve */}
      <g fill="none" strokeWidth="1.3">
        <line x1="148" y1="188" x2="210" y2="188" stroke="#09090b" strokeDasharray="4 4" className="mos-mech-dash" />
        <line x1="148" y1="214" x2="210" y2="214" stroke="#8a6110" strokeDasharray="4 4" className="mos-mech-dash" />
        <line x1="148" y1="240" x2="210" y2="240" stroke="#d93817" strokeDasharray="4 4" className="mos-mech-dash" />
      </g>

      {/* Center: Deterministic Citation Audit Sieve */}
      <rect
        x="210"
        y="108"
        width="56"
        height="188"
        rx="4"
        fill="#09090b"
      />
      <g stroke="rgba(255, 255, 255, 0.35)" strokeWidth="1" strokeDasharray="3 4">
        <line x1="224" y1="130" x2="224" y2="274" />
        <line x1="238" y1="130" x2="238" y2="274" />
        <line x1="252" y1="130" x2="252" y2="274" />
      </g>
      <text
        x="238"
        y="94"
        textAnchor="middle"
        fill="#09090b"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.06em"
      >
        VERIFY
      </text>

      {/* Deflected unretrieved claim -> Bottom Vermilion Strip Tray */}
      <path
        d="M238,296 C238,334 256,348 292,348"
        fill="none"
        stroke="#d93817"
        strokeWidth="1.5"
        strokeDasharray="4 4"
        className="mos-mech-dash"
      />
      <rect
        x="292"
        y="326"
        width="216"
        height="44"
        rx="4"
        fill="rgba(255, 255, 255, 0.92)"
        stroke="#d93817"
        strokeWidth="1.25"
      />
      <g stroke="#d93817" strokeWidth="1.6" strokeLinecap="round">
        <line x1="308" y1="343" x2="318" y2="353" />
        <line x1="318" y1="343" x2="308" y2="353" />
      </g>
      <text
        x="330"
        y="352"
        fill="#d93817"
        fontSize="12"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.04em"
      >
        1 STRIPPED · NO SOURCE
      </text>

      {/* Passing streams into Right Human Review Gate */}
      <line x1="266" y1="188" x2="322" y2="188" stroke="#09090b" strokeWidth="1.3" />
      <line x1="266" y1="214" x2="322" y2="214" stroke="#8a6110" strokeWidth="1.4" strokeDasharray="4 4" className="mos-mech-dash" />

      {/* Right: Corner-Bracketed Human Review Padlock Chamber */}
      <g stroke="#09090b" strokeWidth="1.5" fill="none">
        <polyline points="322,126 322,110 338,110" />
        <polyline points="508,110 524,110 524,126" />
        <polyline points="322,272 322,288 338,288" />
        <polyline points="508,288 524,288 524,272" />
      </g>
      <rect
        x="332"
        y="120"
        width="182"
        height="158"
        rx="4"
        fill="rgba(255, 255, 255, 0.92)"
        stroke="rgba(9, 9, 11, 0.28)"
        strokeWidth="1"
      />

      {/* Crisp dark-ink padlock */}
      <g transform="translate(423, 158)" stroke="#09090b" strokeWidth="1.7" fill="none">
        <rect x="-12" y="-2" width="24" height="18" rx="3" fill="#ffffff" />
        <path d="M-7,-2 V-9 A7,7 0 0 1 7,-9 V-2" />
        <circle cx="0" cy="7" r="2.2" fill="#8a6110" stroke="none" />
      </g>

      <text
        x="423"
        y="204"
        textAnchor="middle"
        fill="#09090b"
        fontSize="12.5"
        fontWeight="500"
        fontFamily="var(--font-display)"
      >
        Human Review Gate
      </text>
      <text
        x="423"
        y="226"
        textAnchor="middle"
        fill="#52504a"
        fontSize="11.5"
        fontFamily="var(--font-mono)"
      >
        [FTC §260.4]
      </text>

      {/* Gold escalation bar */}
      <rect
        x="348"
        y="240"
        width="150"
        height="26"
        rx="3"
        fill="rgba(138, 97, 16, 0.1)"
        stroke="#8a6110"
        strokeWidth="1"
      />
      <text
        x="423"
        y="257"
        textAnchor="middle"
        fill="#8a6110"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.04em"
      >
        ESCALATED → CMO
      </text>
    </svg>
  );
}

/** 4 · SYNTHESISE: 5-to-1 convergence through interlocking 2-Agent Triage orbital ring -> Executive Digest */
function SynthesisePlateDiagram() {
  const laneYs = [88, 151, 215, 279, 342];
  const laneNames = ['Branding', 'PR & Policy', 'Social', 'Product', 'Events'];

  return (
    <svg
      className="mos-mech-svg"
      viewBox="0 0 560 430"
      role="img"
      aria-label="SYNTHESISE: Five channel outputs converge through 2-Agent Triage into one cited Executive Digest"
    >
      {/* Left 5 specialist input pills + converging curves */}
      {laneNames.map((name, idx) => {
        const y = laneYs[idx];
        const curveD = `M140,${y} C192,${y} 194,215 232,215`;
        return (
          <g key={name}>
            <rect
              x="36"
              y={y - 17}
              width="104"
              height="34"
              rx="4"
              fill="rgba(255, 255, 255, 0.9)"
              stroke="rgba(9, 9, 11, 0.3)"
              strokeWidth="1"
            />
            <text
              x="88"
              y={y + 4}
              textAnchor="middle"
              fill="#09090b"
              fontSize="12"
              fontWeight="500"
              fontFamily="var(--font-display)"
            >
              {name}
            </text>
            <path d={curveD} fill="none" stroke="rgba(9, 9, 11, 0.16)" strokeWidth="1.2" />
            <path
              d={curveD}
              fill="none"
              stroke="#09090b"
              strokeWidth="1.2"
              strokeDasharray="4 6"
              className="mos-mech-dash"
            />
          </g>
        );
      })}

      {/* Center: Interlocking 2-Agent Triage Orbital Ring */}
      <g transform="translate(268, 215)">
        <circle cx="-12" cy="0" r="42" fill="rgba(255, 255, 255, 0.72)" stroke="#09090b" strokeWidth="1.25" />
        <circle
          cx="12"
          cy="0"
          r="42"
          fill="rgba(255, 255, 255, 0.52)"
          stroke="#09090b"
          strokeWidth="1.25"
          strokeDasharray="4 4"
        />
        <circle cx="0" cy="0" r="10" fill="#ffffff" stroke="#d93817" strokeWidth="1.6" />
        <circle cx="0" cy="0" r="3.6" fill="#d93817" />
      </g>
      <text
        x="268"
        y="286"
        textAnchor="middle"
        fill="#09090b"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.05em"
      >
        2-AGENT TRIAGE
      </text>

      {/* Output vector into Executive Digest */}
      <line x1="322" y1="215" x2="366" y2="215" stroke="#09090b" strokeWidth="1.6" />
      <polygon points="366,210 376,215 366,220" fill="#09090b" />

      {/* Right: Executive Digest Document Blueprint */}
      <rect
        x="376"
        y="112"
        width="148"
        height="206"
        rx="4"
        fill="rgba(255, 255, 255, 0.94)"
        stroke="#09090b"
        strokeWidth="1.35"
      />
      <text
        x="392"
        y="142"
        fill="#09090b"
        fontSize="13.5"
        fontWeight="500"
        fontFamily="var(--font-display)"
      >
        Executive
      </text>
      <text
        x="392"
        y="160"
        fill="#09090b"
        fontSize="13.5"
        fontWeight="500"
        fontFamily="var(--font-display)"
      >
        Digest
      </text>
      <line x1="392" y1="174" x2="508" y2="174" stroke="rgba(9, 9, 11, 0.16)" strokeWidth="1" />

      {/* Cited evidence lines */}
      <g fill="#3d3c38" fontSize="11.5" fontFamily="var(--font-mono)">
        <circle cx="396" cy="196" r="2.4" fill="#1a6b43" />
        <text x="406" y="200">[SRC-01] Brand</text>
        <circle cx="396" cy="222" r="2.4" fill="#1a6b43" />
        <text x="406" y="226">[SRC-02] Spec</text>
        <circle cx="396" cy="248" r="2.4" fill="#8a6110" />
        <text x="406" y="252">[FTC §260.4]</text>
      </g>

      {/* Dark ink approved footer */}
      <rect x="376" y="280" width="148" height="38" rx="3" fill="#09090b" />
      <text
        x="450"
        y="303"
        textAnchor="middle"
        fill="#ffffff"
        fontSize="11.5"
        fontWeight="500"
        fontFamily="var(--font-mono)"
        letterSpacing="0.05em"
      >
        100% CITED · READY
      </text>
    </svg>
  );
}

function MechanismPlate({ id }) {
  return (
    <div className="mos-mech-plate" string="lerp[]">
      <picture className="mos-mech-plate-bg" aria-hidden="true">
        <source srcSet="/assets/editorial/orb-white-grain.webp" type="image/webp" />
        <img
          src="/assets/editorial/orb-white-grain.jpg"
          alt=""
          width="2400"
          height="1600"
          loading="lazy"
          decoding="async"
        />
      </picture>
      {id === 'ground' && <GroundPlateDiagram />}
      {id === 'specialise' && <SpecialisePlateDiagram />}
      {id === 'govern' && <GovernPlateDiagram />}
      {id === 'synthesise' && <SynthesisePlateDiagram />}
    </div>
  );
}

/**
 * Screen 5B · Item 10 — 4-Mechanism Arrakis Walkthrough (`#platform` Part B)
 * Sticky left rail (`> GROUND`, `SPECIALISE`, `GOVERN`, `SYNTHESISE`) + 4 scroll-lifting spotlight frames
 * (`scale 0.95 -> 1`) pairing Assay's white-stipple (`orb-white-grain.webp`) plates and 4 distinct dark-ink
 * architectural diagrams with top 2-line headline, wide negative space, and 2-3 short bottom lines.
 */
export function AssayAgentWalkthrough() {
  const [activeId, setActiveId] = useState(MECHANISMS[0].id);
  const [revealedIds, setRevealedIds] = useState({});
  const cardRefs = useRef([]);
  const clickLockUntilRef = useRef(0);

  // Register StringTune (`string="lerp[]"`) once mounted
  useEffect(() => {
    const raf = window.requestAnimationFrame(() => {
      window.StringTuneContext?.onDOMChanged?.();
      window.StringTuneContext?.onResize?.();
    });
    return () => window.cancelAnimationFrame(raf);
  }, []);

  // Declarative scale(0.95 -> 1) entrance lift + scroll-driven sticky left-rail sync
  useEffect(() => {
    const nodes = cardRefs.current.filter(Boolean);
    if (!nodes.length || typeof window.IntersectionObserver === 'undefined') return undefined;

    const revealObserver = new IntersectionObserver(
      (entries) => {
        const newlyVisible = [];
        entries.forEach((entry) => {
          const id = entry.target?.dataset?.mechId;
          if (entry.isIntersecting && id) {
            newlyVisible.push(id);
          }
        });
        if (newlyVisible.length) {
          setRevealedIds((prev) => {
            let changed = false;
            const next = { ...prev };
            newlyVisible.forEach((id) => {
              if (!next[id]) {
                next[id] = true;
                changed = true;
              }
            });
            return changed ? next : prev;
          });
        }
      },
      { threshold: 0.06 },
    );

    const activeObserver = new IntersectionObserver(
      (entries) => {
        if (performance.now() < clickLockUntilRef.current) return;
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
        const nextId = visible?.target?.dataset?.mechId;
        if (nextId) {
          setActiveId(nextId);
        }
      },
      { rootMargin: '-32% 0px -48% 0px', threshold: [0.1, 0.35, 0.6] },
    );

    nodes.forEach((node) => {
      revealObserver.observe(node);
      activeObserver.observe(node);
    });

    return () => {
      revealObserver.disconnect();
      activeObserver.disconnect();
    };
  }, []);

  function handleRailClick(id, idx) {
    clickLockUntilRef.current = performance.now() + 700;
    setActiveId(id);
    const target = cardRefs.current[idx];
    if (target) {
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      target.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' });
    }
  }

  return (
    <div id="platform-walkthrough" className="mos-mech-wrap">
      <div className="mos-mech-grid">
        {/* Sticky Left Rail: > GROUND · SPECIALISE · GOVERN · SYNTHESISE */}
        <nav className="mos-mech-rail" aria-label="System architecture mechanisms">
          {MECHANISMS.map((item, idx) => {
            const isSelected = item.id === activeId;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={isSelected ? 'step' : undefined}
                className={`mos-mech-rail-btn${isSelected ? ' is-active' : ''}`}
                onClick={() => handleRailClick(item.id, idx)}
              >
                <span className="mos-mech-chevron" aria-hidden="true">
                  {isSelected ? '>' : ''}
                </span>
                <span>{item.navLabel}</span>
              </button>
            );
          })}
        </nav>

        {/* 4 Vertically Stacked Arrakis Spotlight Frames */}
        <div className="mos-mech-stack">
          {MECHANISMS.map((item, idx) => {
            const isActive = item.id === activeId;
            return (
              <article
                key={item.id}
                id={`mechanism-${item.id}`}
                data-mech-id={item.id}
                ref={(el) => {
                  cardRefs.current[idx] = el;
                }}
                className={`mos-mech-card${isActive ? ' is-active' : ''}${revealedIds[item.id] ? ' is-visible' : ''}`}
              >
                <span className="mos-mech-tick mos-mech-tick-tl" aria-hidden="true" />
                <span className="mos-mech-tick mos-mech-tick-tr" aria-hidden="true" />
                <span className="mos-mech-tick mos-mech-tick-bl" aria-hidden="true" />
                <span className="mos-mech-tick mos-mech-tick-br" aria-hidden="true" />

                <MechanismPlate id={item.id} />

                <div className="mos-mech-copy">
                  <h3 className="mos-mech-headline">{item.headline}</h3>
                  <p className="mos-mech-body">{item.body}</p>
                </div>
              </article>
            );
          })}
        </div>
      </div>
    </div>
  );
}
