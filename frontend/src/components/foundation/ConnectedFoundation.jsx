import { useEffect, useMemo, useRef } from 'react';
import { createExampleCatalog } from '../../lib/exampleCatalog';
import { useHomepageScroll } from '../../lib/useHomepageScroll';
import { useStringTune } from '../../lib/useStringTune';
import ConnectedDiscovery from './ConnectedDiscovery';
import { BracketNavbar } from '../motion/BracketNavbar';
import { EditorialHeroHUD } from '../motion/EditorialHeroHUD';
import { DevGridOverlay } from '../motion/DevGridOverlay';
import { AssayFooter } from '../motion/AssayFooter';
import './foundation.css';
import './connected.css';

const workingName = 'Assay';
const NAV_ITEMS = [
  { href: '#agents-stack', label: 'Agents' },
  { href: '#platform-walkthrough', label: 'Platform' },
  { href: '#results', label: 'How it works' },
];

export default function ConnectedFoundation({ onOpenConsole }) {
  const pageRef = useRef(null);
  useHomepageScroll();
  useStringTune();
  const catalog = useMemo(() => createExampleCatalog(), []);

  useEffect(() => {
    const id = window.location.hash.slice(1);
    if (!['top', 'agents', 'introduction', 'platform', 'agents-stack', 'platform-walkthrough', 'results', 'how-its-built'].includes(id)) return;
    const frame = requestAnimationFrame(() => {
      document.getElementById(id)?.scrollIntoView();
    });
    return () => cancelAnimationFrame(frame);
  }, []);

  return <div ref={pageRef} className="marketing-page connected-page with-grain" data-treatment="type" id="top">
    <BracketNavbar
      brandName={workingName}
      items={NAV_ITEMS}
      onOpenConsole={onOpenConsole}
      ariaLabel="Showcase"
    />
    <main className="mos-page-main">
      <DevGridOverlay />
      <EditorialHeroHUD brandName={workingName} />
      <div className="mos-ash-canvas">
        <ConnectedDiscovery catalog={catalog} onOpenConsole={onOpenConsole} />
        <AssayFooter onOpenConsole={onOpenConsole} />
      </div>
    </main>
  </div>;
}
