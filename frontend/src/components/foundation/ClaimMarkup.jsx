import { useCallback, useLayoutEffect, useRef } from 'react';
import { useClaimPlayback } from './useClaimPlayback';
import { ClaimDraftingLines } from './ClaimDraftingLines';
import { usePublicExample } from './usePublicExample';
import './claimMarkup.css';

function ProposedClaim({ brief, compact }) {
  const quoted = brief.match(/^(.*?)(“[^”]+”)(.*)$/s);
  if (!quoted) return <p className="claim-quote">{brief}</p>;

  const [, before, claim, after] = quoted;
  // This example annotates the absolute claim. Preserve other wording as saved.
  const phrase = /\bzero-waste\b/i.exec(claim);
  return <>
    {!compact && before.trim() && <p className="claim-context">{before.trim()}</p>}
    <blockquote className="claim-quote">
      {phrase ? <>{claim.slice(0, phrase.index)}<mark>{phrase[0]}</mark>{claim.slice(phrase.index + phrase[0].length)}</> : claim}
    </blockquote>
    {!compact && after.trim() && <p className="claim-context">{after.trim()}</p>}
  </>;
}

function Recommendation({ text, compact }) {
  const quoted = text.match(/^(.*?)(“[^”]+”)(.*)$/s);
  if (!quoted) return <p>{text}</p>;
  const [, before, wording, after] = quoted;
  if (compact) return <p><strong>{wording}</strong></p>;
  return <p>{before}<strong>{wording}</strong>{after}</p>;
}

export function ClaimMarkup({ catalog, fallback, headingRef }) {
  const { current, retry } = usePublicExample(catalog, 'pr');
  useLayoutEffect(() => {
    const heading = headingRef.current;
    // The loading outline can be too short to scroll up to the heading.
    if (current?.state === 'available' && heading === document.activeElement) {
      heading.scrollIntoView?.({ block: 'start', behavior: 'instant' });
    }
  }, [current, headingRef]);
  if (current?.state !== 'available') {
    return <>
      {fallback}
      {current ? <div className="agent-result-state">
        <p role="alert">The PR &amp; Policy example couldn’t load.</p>
        <button type="button" className="text-action" onClick={() => {
          headingRef.current?.focus({ preventScroll: true });
          retry();
        }}>Try again</button>
      </div> : <p role="status" className="agent-result-state">
        <span className="connected-pixels" aria-hidden="true" />Loading example…
      </p>}
    </>;
  }

  return <RedlineClaimInspector presentation={current.presentation} headingRef={headingRef} />;
}

const beats = [
  ['Claim', 'Proposed claim'],
  ['Evidence', 'Evidence checkpoint'],
  ['Review', 'Human review gate'],
];
const guidanceUrl = 'https://www.ftc.gov/business-guidance/resources/environmental-claims-summary-green-guides';

function RedlineClaimInspector({ presentation, headingRef }) {
  const { input, output, governance, evidence } = presentation;
  const article = useRef(null);
  const source = evidence.facts.find(fact => fact.sourceUrl === guidanceUrl);
  // This instrument explains this particular saved claim and its actual escalation.
  // Other valid examples still have a complete, attributable static presentation.
  const supportsPlayback = typeof ResizeObserver !== 'undefined' && typeof IntersectionObserver !== 'undefined'
    && typeof requestAnimationFrame === 'function' && typeof window.matchMedia === 'function';
  const claim = input.text.match(/“[^”]+”/)?.[0];
  const enabled = Boolean(supportsPlayback && source && claim && /\bzero-waste\b/i.test(claim) && governance.escalated);
  const restoreReadingFocus = useCallback(() => {
    if (article.current?.contains(document.activeElement)
      && document.activeElement.closest('.claim-console, .claim-details')) {
      headingRef.current?.focus({ preventScroll: true });
    }
  }, [headingRef]);
  const { mode, beat, reduced, play, pause, seek } = useClaimPlayback(article, enabled, restoreReadingFocus);
  const showControls = enabled && !reduced;
  return <article ref={article} className="claim-markup" aria-label="Claim markup"
    data-playback={mode} data-beat={beat}>
    {showControls && <div className="claim-console">
      <div className="claim-transport">
        <h4>Redline Claim Inspector</h4>
        <div role="group" aria-label="Playback">
          <button type="button" onClick={mode === 'playing' ? pause : () => play()}>
            {mode === 'playing' ? 'Pause' : 'Play'}
          </button>
          <button type="button" onClick={() => play(true)}>Replay</button>
        </div>
      </div>
      <div role="group" aria-label="Explanation beats" className="claim-beats">
        {beats.map(([label, name], index) => {
          const number = String(index + 1).padStart(2, '0');
          return <button key={name} type="button" aria-label={`[${number}] ${label} · ${name}`}
            aria-current={beat === index + 1 ? 'step' : undefined} onClick={() => seek(index)}>
            <span aria-hidden="true">[{number}]</span> {label}
          </button>;
        })}
      </div>
    </div>}
    <p className="claim-context">Illustrative PR &amp; Policy example for a fictional repair and trade-in service</p>
    <div className="claim-drawing" data-instrument={showControls}>
      <div className="claim-markup-grid">
        <div className="claim-submission">
          <h4>Proposed claim</h4>
          <ProposedClaim brief={input.text} compact={showControls} />
        </div>
        <div className="claim-checkpoint">
          <h4>Evidence checkpoint</h4>
          {!showControls && <p>{output.rationale}</p>}
          <ul>
            {evidence.facts.map(fact => <li key={fact.id}>
              {!showControls && <p>{fact.content}</p>}
              <a className="text-action" data-claim-source={fact === source ? '' : undefined}
                href={fact.sourceUrl} target="_blank" rel="noreferrer">{fact.title}</a>
            </li>)}
          </ul>
        </div>
      </div>
      <div className="claim-markup-grid claim-outcome">
        <div className="claim-recommendation">
          <h4>Recommendation</h4>
          <Recommendation text={output.text} compact={showControls} />
        </div>
        <div className="claim-review">
          <h4>{governance.escalated ? <mark>Human review required</mark> : 'Human review'}</h4>
          <p>No reviewer decision is recorded in this example.</p>
          {!showControls && <p className="claim-context">{output.risks}</p>}
        </div>
      </div>
      {showControls && <ClaimDraftingLines />}
    </div>
    {showControls && <details className="claim-details">
      <summary>Full example and source notes</summary>
      <p>{input.text}</p>
      <p>{output.rationale}</p>
      {evidence.facts.map(fact => <p key={fact.id}>{fact.content}</p>)}
      <Recommendation text={output.text} />
      <p>{output.risks}</p>
    </details>}
  </article>;
}
