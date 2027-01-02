import { FlexLensCarousel3D } from '../motion/FlexLensCarousel3D';
import { IntroOrbitalBand } from '../motion/IntroOrbitalBand';
import { AssayPlatformShowcase } from '../motion/AssayPlatformShowcase';
import { AtmosphericInterlude } from '../motion/AtmosphericInterlude';
import { RecordedRunProof } from '../motion/RecordedRunProof';

export default function ConnectedDiscovery({ catalog, onOpenConsole }) {
  return (
    <>
      <FlexLensCarousel3D />
      <IntroOrbitalBand />
      <AssayPlatformShowcase />
      <div id="threshold-results-runway" className="mos-threshold-results-flow">
        <div id="results" className="mos-results-anchor" tabIndex={-1} aria-hidden="true" />
        <div className="mos-threshold-sticky">
          <AtmosphericInterlude />
          <RecordedRunProof catalog={catalog} onOpenConsole={onOpenConsole} />
        </div>
      </div>
    </>
  );
}
