import { createContext, useContext } from 'react';

export const ThemeContext = createContext({
  theme: 'dark',
  setTheme: () => {},
  toggleTheme: () => {},
});

export function useDualTheme() {
  return useContext(ThemeContext);
}
