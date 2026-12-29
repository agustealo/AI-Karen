import React from 'react';

/**
 * Measures the actual rendered width of a container (not the viewport).
 *
 * KIS-UX-12H: the observed node does not exist on the first render — the
 * results container mounts only after evidence arrives. A one-shot effect
 * therefore exited before the element existed and the workspace kept using
 * the viewport width. The callback ref re-runs the effect whenever the real
 * node attaches or detaches, so the loading -> results transition and later
 * resizes are both measured.
 */
export function useContainerWidth<T extends HTMLElement>() {
  const [element, setElement] = React.useState<T | null>(null);
  const initialWidth = typeof window !== 'undefined' ? window.innerWidth : 0;
  const [width, setWidth] = React.useState(initialWidth);
  const ref = React.useCallback((node: T | null) => {
    setElement(node);
  }, []);

  React.useEffect(() => {
    if (!element) return;

    const measure = () => {
      const host = element.isConnected ? element : null;
      const measured = host ? host.getBoundingClientRect().width : 0;
      const next = measured > 0 ? measured : window.innerWidth;
      if (next > 0) setWidth(next);
    };

    measure();

    if (typeof ResizeObserver === 'undefined') {
      // jsdom and very old browsers: re-measure on window resize.
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const next = entry.contentRect.width;
        if (next > 0) setWidth(next);
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);

  return [ref, width] as const;
}
