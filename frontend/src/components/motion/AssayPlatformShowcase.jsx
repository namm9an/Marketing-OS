import { useState } from 'react';
import { AssayIsometricStack } from './AssayIsometricStack';
import { AssayAgentWalkthrough } from './AssayAgentWalkthrough';

/**
 * Screen 5 · Original `Assay` Platform & Agent Showcase (`#platform`)
 * Synchronizes the 5-Layer Isometric Architectural Stack (Part A) with the
 * Sticky Left-Rail Specialist Walkthrough (Part B) in pure Obsidian + Smoky Frosted Ash + Vermilion.
 */
export function AssayPlatformShowcase() {
  const [activeId, setActiveId] = useState('pr');

  return (
    <section id="platform" tabIndex={-1} data-nav-surface="dark" aria-labelledby="platform-title">
      <AssayIsometricStack
        activeId={activeId}
        onSelectLayer={setActiveId}
      />
      <AssayAgentWalkthrough
        activeId={activeId}
        onSelectLayer={setActiveId}
      />
    </section>
  );
}
