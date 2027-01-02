import { useCallback, useEffect, useMemo, useState } from 'react';
import { ThemeContext } from './useDualTheme';

const STORAGE_KEY = 'marketing-os-theme';

function applyThemeToDocument(nextTheme) {
  if (typeof document === 'undefined') return;
  document.documentElement.setAttribute('data-theme', nextTheme);
  document.documentElement.style.colorScheme = nextTheme;
  try {
    window.localStorage.setItem(STORAGE_KEY, nextTheme);
  } catch {
    /* ignore storage errors */
  }
}

export function DualThemeProvider({ children }) {
  const [theme] = useState('dark');

  useEffect(() => {
    applyThemeToDocument('dark');
  }, []);

  const setTheme = useCallback(() => {
    applyThemeToDocument('dark');
  }, []);

  const toggleTheme = useCallback(() => {
    applyThemeToDocument('dark');
  }, []);

  const value = useMemo(
    () => ({ theme, setTheme, toggleTheme }),
    [theme, setTheme, toggleTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}
