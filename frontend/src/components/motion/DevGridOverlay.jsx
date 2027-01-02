import { useEffect, useState } from 'react';

/**
 * Development-only 12-column (desktop) / 4-column (mobile) grid overlay.
 * Toggle with the `G` key when focus is not inside an editable field.
 */
export function DevGridOverlay() {
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!import.meta.env.DEV) return undefined;

    const onKeyDown = (event) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key !== 'g' && event.key !== 'G') return;
      const target = event.target;
      const tag = target?.tagName?.toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || target?.isContentEditable) {
        return;
      }
      setVisible((prev) => !prev);
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  if (!import.meta.env.DEV || !visible) return null;

  return (
    <div
      aria-hidden="true"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 9999,
        pointerEvents: 'none',
        paddingInline: 'var(--grid-margin, 72px)',
        display: 'grid',
        gridTemplateColumns: 'repeat(var(--grid-cols, 12), minmax(0, 1fr))',
        gap: 'var(--grid-gap, 24px)',
      }}
    >
      {Array.from({ length: 12 }).map((_, i) => (
        <div
          key={i}
          style={{
            height: '100%',
            background: 'rgba(255, 90, 55, 0.06)',
            borderLeft: '1px solid rgba(255, 90, 55, 0.16)',
            borderRight: '1px solid rgba(255, 90, 55, 0.16)',
          }}
        />
      ))}
    </div>
  );
}
