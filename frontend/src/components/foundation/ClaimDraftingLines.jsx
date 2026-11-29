import { useLayoutEffect, useRef } from 'react';

// Route around reflowing copy and attach to the actual citation and marked word.
// Recalculate on layout/font changes only; playback just changes stroke progress.
export function ClaimDraftingLines() {
  const tether = useRef(null);
  const bracket = useRef(null);
  const upper = useRef(null);
  const lower = useRef(null);
  useLayoutEffect(() => {
    const scene = tether.current.ownerSVGElement.parentElement;
    const phrase = scene.querySelector('.claim-quote mark');
    const source = scene.querySelector('[data-claim-source]');
    const recommendation = scene.querySelector('.claim-recommendation h4');
    const review = scene.querySelector('.claim-review h4');
    const sheet = scene.querySelector('.claim-submission');
    const checkpoint = scene.querySelector('.claim-checkpoint');
    function measure() {
      if (!phrase || !source) return;
      const bounds = scene.getBoundingClientRect();
      const mark = phrase.getBoundingClientRect();
      const cite = source.getBoundingClientRect();
      const left = mark.left - bounds.left;
      const right = mark.right - bounds.left;
      const baseline = mark.bottom - bounds.top + 3;
      const sx = cite.left - bounds.left - 3;
      const sy = cite.top - bounds.top + 9;
      const sideBySide = checkpoint.offsetLeft > sheet.offsetLeft + sheet.offsetWidth - 1;
      const gutter = sideBySide ? checkpoint.offsetLeft - 8 : 5;
      const end = sideBySide ? right : left;
      tether.current.setAttribute('d', `M ${sx} ${sy} Q ${gutter} ${sy} ${gutter} ${sy - 12} V ${baseline + 12} Q ${gutter} ${baseline} ${gutter + (sideBySide ? -12 : 12)} ${baseline} H ${end}`);
      bracket.current.setAttribute('d', `M ${left} ${baseline - 4} v 4 H ${right} v -4`);
      const stem = 5;
      const topY = recommendation.getBoundingClientRect().top - bounds.top + 10;
      const bottomY = review.getBoundingClientRect().top - bounds.top + 10;
      upper.current.setAttribute('d', `M ${stem} ${topY - 10} Q ${stem} ${topY} 15 ${topY} H 23`);
      lower.current.setAttribute('d', `M ${stem} ${topY - 10} V ${bottomY - 10} Q ${stem} ${bottomY} 15 ${bottomY} H 23`);
    }
    measure();
    const observer = new ResizeObserver(measure);
    for (const node of [scene, sheet, checkpoint, recommendation, review]) observer.observe(node);
    document.fonts?.addEventListener('loadingdone', measure);
    return () => {
      observer.disconnect();
      document.fonts?.removeEventListener('loadingdone', measure);
    };
  }, []);

  return <svg className="claim-drafting-lines" aria-hidden="true" focusable="false">
    <path ref={tether} className="claim-tether" pathLength="1" />
    <path ref={bracket} className="claim-bracket" pathLength="1" />
    <path ref={upper} className="claim-upper-rail" pathLength="1" />
    <path ref={lower} className="claim-lower-rail" pathLength="1" />
  </svg>;
}
