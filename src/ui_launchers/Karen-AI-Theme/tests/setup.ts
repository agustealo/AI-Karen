import { vi } from 'vitest';

/**
 * Polyfill for Webpack's require.context for Vitest/Vite.
 */
const mockContext = Object.assign(
  (key: string) => ({ default: () => null }),
  {
    keys: () => [] as string[],
    resolve: (key: string) => key,
    id: 'mock-context',
  }
);

// Stub global require and require.context
vi.stubGlobal('require', Object.assign(
  (id: string) => {
    if (id === 'webpack-env') return {};
    throw new Error(`Mock require cannot find module: ${id}`);
  },
  {
    context: vi.fn(() => mockContext)
  }
));

// Global mocks for common browser APIs
if (typeof window !== 'undefined') {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation(query => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(), // deprecated
      removeListener: vi.fn(), // deprecated
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class ResizeObserver {
    private callback: ResizeObserverCallback;
    constructor(callback: ResizeObserverCallback) {
      this.callback = callback;
    }
    observe(target: Element) {
      if (
        target.classList?.contains('react-flow') ||
        target.classList?.contains('react-flow__node') ||
        target.getAttribute?.('data-testid') === 'studio-graph-canvas'
      ) {
        this.callback(
          [{ target, contentRect: { width: 800, height: 520, top: 0, left: 0, bottom: 520, right: 800, x: 0, y: 0, toJSON: () => ({}) } as DOMRectReadOnly } as ResizeObserverEntry],
          this
        );
      }
    }
    unobserve() {}
    disconnect() {}
  };
}

if (typeof globalThis.DOMMatrixReadOnly === 'undefined') {
  globalThis.DOMMatrixReadOnly = class DOMMatrixReadOnly {
    m11 = 1;
    m22 = 1;
    m41 = 0;
    m42 = 0;
    constructor(init?: string | number[]) {
      if (Array.isArray(init) && init.length >= 6) {
        this.m11 = init[0];
        this.m22 = init[3];
        this.m41 = init[4];
        this.m42 = init[5];
      }
    }
  } as unknown as typeof DOMMatrixReadOnly;
}

if (typeof HTMLElement !== 'undefined') {
  const measureSize = (el: Element): [number, number] | null => {
    if (el.classList?.contains('react-flow') || el.getAttribute?.('data-testid') === 'studio-graph-canvas') return [800, 520];
    if (el.classList?.contains('react-flow__node')) return [224, 80];
    if (el.classList?.contains('react-flow__handle')) return [12, 12];
    return null;
  };
  const origGetBCR = HTMLElement.prototype.getBoundingClientRect;
  HTMLElement.prototype.getBoundingClientRect = function () {
    const rect = origGetBCR.call(this);
    const size = rect.width === 0 && rect.height === 0 ? measureSize(this) : null;
    if (size) {
      return { x: 0, y: 0, top: 0, left: 0, bottom: size[1], right: size[0], width: size[0], height: size[1], toJSON: () => ({}) } as DOMRect;
    }
    return rect;
  };
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get() { return measureSize(this)?.[0] ?? 0; },
  });
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get() { return measureSize(this)?.[1] ?? 0; },
  });
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get() { return measureSize(this)?.[0] ?? 0; },
  });
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
    configurable: true,
    get() { return measureSize(this)?.[1] ?? 0; },
  });
}

if (typeof SVGElement !== 'undefined' && !('getBBox' in SVGElement.prototype)) {
  Object.defineProperty(SVGElement.prototype, 'getBBox', {
    configurable: true,
    value: () => ({ x: 0, y: 0, width: 100, height: 24 }),
  });
}
