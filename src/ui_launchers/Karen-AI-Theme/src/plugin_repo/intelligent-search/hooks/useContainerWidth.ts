import React from 'react';

/**
 * Measures the actual rendered width of a container (not the viewport).
 * Structural layout decisions must be based on the space the workspace really
 * has after the global shell, per the KIS-UX-12 directive.
 */
export function useContainerWidth<T extends HTMLElement>() {
  const ref = React.useRef<T | null>(null);
  const initialWidth = typeof window !== 'undefined' ? window.innerWidth : 0;
  const [width, setWidth] = React.useState(initialWidth);

  React.useEffect(() => {
    const element = ref.current;
    if (!element) return;
    if (typeof ResizeObserver === 'undefined') {
      setWidth(window.innerWidth);
      return;
    }
    setWidth(element.getBoundingClientRect().width || window.innerWidth);
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const next = entry.contentRect.width;
        if (next > 0) setWidth(next);
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  return [ref, width] as const;
}
