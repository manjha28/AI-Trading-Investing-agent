import { useEffect, useRef, useState, type RefObject } from 'react';
import { reducedMotion } from './types';

/** Calls frame(t) on every animation frame, but only while the element is on screen and the tab is visible, so an animation that
 * nobody can see costs nothing. With reduced motion it never loops; callers draw once when their inputs change instead. */
export function useFrameLoop(ref: RefObject<Element | null>, frame: (t: number) => void, enabled = true): void {
  const fr = useRef(frame);
  fr.current = frame;
  useEffect(() => {
    const el = ref.current;
    if (!enabled || !el || reducedMotion()) return undefined;
    let raf = 0;
    let onScreen = true;
    const stop = () => { if (raf) { window.cancelAnimationFrame(raf); raf = 0; } };
    const run = () => { if (!raf && onScreen && !document.hidden) raf = window.requestAnimationFrame(loop); };
    function loop(t: number) { raf = 0; fr.current(t); run(); }
    let io: IntersectionObserver | null = null;
    if (typeof IntersectionObserver !== 'undefined') {
      io = new IntersectionObserver((es) => { onScreen = es.some((e) => e.isIntersecting); if (onScreen) run(); else stop(); });
      io.observe(el);
    }
    const vis = () => { if (document.hidden) stop(); else run(); };
    document.addEventListener('visibilitychange', vis);
    run();
    return () => { stop(); io?.disconnect(); document.removeEventListener('visibilitychange', vis); };
  }, [ref, enabled]);
}

/** Changes when the page theme changes (the data-theme or class attribute on the root element), so canvas colours read from CSS
 * custom properties once per theme instead of on every frame. */
export function useThemeTick(): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    if (typeof MutationObserver === 'undefined') return undefined;
    const mo = new MutationObserver(() => setN((v) => v + 1));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    return () => mo.disconnect();
  }, []);
  return n;
}
