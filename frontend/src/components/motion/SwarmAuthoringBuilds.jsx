/**
 * Full-Bleed Editorial Results (inspired by @kopp Reels DgqhvlxoEa1, DgeGxItKpBF, DhOmbnwJ0i2, DhL7SvEoPvj).
 * Zero sprint-board cards, zero uppercase eyebrow pills, zero Jira badges.
 * Uses the 5 bespoke 1440×810 35mm documentary editorial photographs full-bleed behind clean typography.
 */

const SPECIALIST_RESULTS = {
  branding: {
    index: '01 · Branding',
    source: 'FTC Green Guides',
    slug: 'branding',
    alt: 'Minimalist linen-bound identity grid book beside dark ceramic and steel swatches on slate and travertine',
    headline: 'Understand your options before you replace.',
    summary: 'Assessment, repair quote, and trade-in offer presented as three separate steps.',
    accentRule: false,
    metrics: [
      { key: 'Axis', value: 'Proof × Repair' },
      { key: 'Voice', value: 'Direct, Clear' },
      { key: 'Status', value: 'Ready' },
    ],
  },
  pr: {
    index: '02 · PR & Policy',
    source: 'FTC §260.4',
    slug: 'pr',
    alt: 'Shallow depth-of-field close-up of brushed gunmetal broadcast microphones on a dark lectern',
    headlinePrefix: 'Every trade-in is a ',
    strike: 'zero-waste',
    headlineSuffix: ' verified option.',
    summary: 'Unqualified claim stripped against FTC §260.4 and held for CMO sign-off.',
    accentRule: true,
    metrics: [
      { key: 'Stripped', value: '“zero-waste”', accent: true },
      { key: 'Rule', value: 'FTC §260.4' },
      { key: 'Gate', value: 'CMO Sign-off', accent: true },
    ],
  },
  product_marketing: {
    index: '03 · Product',
    source: 'Confirmed Terms',
    slug: 'product',
    alt: 'Disassembled matte-black anodized smartphone frame and glass display on dark slate workbench',
    headline: 'Two clear paths. Zero invented savings.',
    summary: 'Confirmed 90-day warranty and separate valuation terms before any customer commits.',
    accentRule: false,
    metrics: [
      { key: 'Warranty', value: '90 Days' },
      { key: 'Paths', value: 'Repair / Trade-In' },
      { key: 'Claims Cut', value: '0 Unverified' },
    ],
  },
  social: {
    index: '04 · Social',
    source: 'EPA Guidance',
    slug: 'social',
    alt: 'Pedestrians in subtle dusk motion blur across a rain-damp dark granite plaza with warm street lighting',
    headline: 'Before you hand over your device.',
    summary: 'Back up files, wipe personal accounts, and check battery handling across X, LinkedIn, and Email.',
    accentRule: false,
    metrics: [
      { key: 'Prep Steps', value: '3 EPA Checks' },
      { key: 'Channels', value: 'X · LinkedIn · Email' },
      { key: 'Review', value: '2-Layer Passed' },
    ],
  },
  events: {
    index: '05 · Field Events',
    source: 'Local Venue Scope',
    slug: 'events',
    alt: 'Modernist raw-concrete amphitheater pavilion at twilight lit by recessed warm amber floor lighting',
    headline: 'Local clinic. Scoped before launch.',
    summary: 'Check-in prep, device-care Q&A, and optional assessment slots bounded to confirmed room capacity.',
    accentRule: true,
    metrics: [
      { key: 'Schedule', value: '10:00 – 12:45' },
      { key: 'Format', value: 'Clinic & Q&A' },
      { key: 'State', value: 'Unscheduled Draft', accent: true },
    ],
  },
};

function FullBleedEditorialResult({ data }) {
  return (
    <article
      className="mos-ed-stage"
      data-swarm-el
      data-swarm-kind="rect"
      data-swarm-tier="0"
      data-swarm-accent="true"
    >
      {/* Full-bleed 35mm documentary photograph */}
      <div
        className="mos-ed-media"
        data-swarm-el
        data-swarm-kind="media"
        data-swarm-tier="1"
        data-swarm-accent="true"
      >
        <picture className="mos-ed-pic">
          <source srcSet={`/assets/editorial/swarm-${data.slug}.webp`} type="image/webp" />
          <img
            src={`/assets/editorial/swarm-${data.slug}.jpg`}
            alt={data.alt}
            width="1440"
            height="810"
            loading="eager"
            decoding="sync"
          />
        </picture>
        <div className="mos-ed-scrim" aria-hidden="true" />
      </div>

      {/* Top edge-to-edge editorial bar (no boxes, no pills) */}
      <div className="mos-ed-top">
        <span className="mos-ed-index" data-swarm-el data-swarm-kind="text" data-swarm-tier="0">
          {data.index}
        </span>
        <span className="mos-ed-source" data-swarm-el data-swarm-kind="text" data-swarm-tier="0">
          {data.source}
        </span>
      </div>

      <div
        className={`mos-ed-rule ${data.accentRule ? 'is-accent' : ''}`}
        data-swarm-el
        data-swarm-kind="line"
        data-swarm-tier="0"
        data-swarm-accent={data.accentRule ? 'true' : undefined}
        aria-hidden="true"
      />

      {/* Bottom spread editorial composition (zero cards, zero borders around copy) */}
      <div className="mos-ed-bottom">
        <div className="mos-ed-copy">
          <h3 className="mos-ed-headline" data-swarm-el data-swarm-kind="text" data-swarm-tier="1">
            {data.strike ? (
              <>
                {data.headlinePrefix}
                <span className="mos-ed-strike">{data.strike}</span>
                {data.headlineSuffix}
              </>
            ) : (
              data.headline
            )}
          </h3>
          <p className="mos-ed-body" data-swarm-el data-swarm-kind="text" data-swarm-tier="2">
            {data.summary}
          </p>
        </div>

        <div className="mos-ed-colophon">
          <div
            className={`mos-ed-rule ${data.accentRule ? 'is-accent' : ''}`}
            data-swarm-el
            data-swarm-kind="line"
            data-swarm-tier="2"
            data-swarm-accent={data.accentRule ? 'true' : undefined}
            aria-hidden="true"
          />
          <dl className="mos-ed-metrics">
            {data.metrics.map((m) => (
              <div
                key={m.key}
                className="mos-ed-metric"
                data-swarm-el
                data-swarm-kind="rect"
                data-swarm-tier="2"
              >
                <dt data-swarm-el data-swarm-kind="text" data-swarm-tier="3">{m.key}</dt>
                <dd
                  className={m.accent ? 'is-accent' : undefined}
                  data-swarm-el
                  data-swarm-kind="text"
                  data-swarm-tier="3"
                >
                  {m.value}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </article>
  );
}

function FullBleedTriageDiptych() {
  return (
    <article
      className="mos-ed-stage is-diptych"
      data-swarm-el
      data-swarm-kind="rect"
      data-swarm-tier="0"
      data-swarm-accent="true"
    >
      <div className="mos-ed-diptych">
        {/* Lane A · Branding */}
        <div className="mos-ed-half">
          <div
            className="mos-ed-media"
            data-swarm-el
            data-swarm-kind="media"
            data-swarm-tier="1"
          >
            <picture className="mos-ed-pic">
              <source srcSet="/assets/editorial/swarm-branding.webp" type="image/webp" />
              <img
                src="/assets/editorial/swarm-branding.jpg"
                alt="Identity grid book beside ceramic and steel swatches"
                width="1440"
                height="810"
                loading="eager"
                decoding="sync"
              />
            </picture>
            <div className="mos-ed-scrim is-half" aria-hidden="true" />
          </div>
          <div className="mos-ed-half-inner">
            <span className="mos-ed-index" data-swarm-el data-swarm-kind="text" data-swarm-tier="0">
              Lane A · Branding
            </span>
            <h3 className="mos-ed-headline is-half" data-swarm-el data-swarm-kind="text" data-swarm-tier="1">
              Lead with repair-first clarity.
            </h3>
          </div>
        </div>

        {/* Center vertical isolation hairline */}
        <div className="mos-ed-wall" aria-hidden="true">
          <div
            className="mos-ed-wall-line"
            data-swarm-el
            data-swarm-kind="line"
            data-swarm-tier="0"
            data-swarm-accent="true"
          />
          <span
            className="mos-ed-wall-tag"
            data-swarm-el
            data-swarm-kind="rect"
            data-swarm-tier="2"
            data-swarm-accent="true"
          >
            0 cross-writes
          </span>
        </div>

        {/* Lane B · PR & Policy */}
        <div className="mos-ed-half">
          <div
            className="mos-ed-media"
            data-swarm-el
            data-swarm-kind="media"
            data-swarm-tier="1"
            data-swarm-accent="true"
          >
            <picture className="mos-ed-pic">
              <source srcSet="/assets/editorial/swarm-pr.webp" type="image/webp" />
              <img
                src="/assets/editorial/swarm-pr.jpg"
                alt="Broadcast microphones on a dark lectern"
                width="1440"
                height="810"
                loading="eager"
                decoding="sync"
              />
            </picture>
            <div className="mos-ed-scrim is-half" aria-hidden="true" />
          </div>
          <div className="mos-ed-half-inner">
            <span className="mos-ed-index" data-swarm-el data-swarm-kind="text" data-swarm-tier="0">
              Lane B · PR &amp; Policy
            </span>
            <h3 className="mos-ed-headline is-half" data-swarm-el data-swarm-kind="text" data-swarm-tier="1">
              Flag <span className="mos-ed-strike">zero-waste</span> against FTC §260.4.
            </h3>
          </div>
        </div>
      </div>

      {/* Reconciled bottom hairline */}
      <div className="mos-ed-reconcile">
        <div
          className="mos-ed-rule is-accent"
          data-swarm-el
          data-swarm-kind="line"
          data-swarm-tier="2"
          data-swarm-accent="true"
          aria-hidden="true"
        />
        <p className="mos-ed-reconcile-txt" data-swarm-el data-swarm-kind="text" data-swarm-tier="3">
          Reconciled: show repair and trade-in separately, held at CMO gate.
        </p>
      </div>
    </article>
  );
}

export function SwarmBuildStage({ agentId = 'branding' }) {
  if (agentId === 'triage') {
    return <FullBleedTriageDiptych />;
  }
  const data = SPECIALIST_RESULTS[agentId] || SPECIALIST_RESULTS.branding;
  return <FullBleedEditorialResult data={data} />;
}
