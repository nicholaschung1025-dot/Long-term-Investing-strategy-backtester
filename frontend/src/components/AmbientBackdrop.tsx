import React, { useEffect, useRef } from "react";

const LERP = 0.14;
const SETTLE_PX = 0.5;

/**
 * Fixed, decorative backdrop layer: micro-dot grid, two drifting ambient
 * orbs, and a cursor-following spotlight. Pointer tracking runs entirely
 * outside React state (CSS custom props on the ref'd node) so idle CPU is 0%.
 */
export const AmbientBackdrop: React.FC = () => {
  const backdropRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ||
      window.matchMedia("(pointer: coarse)").matches
    ) {
      return;
    }

    const target = { x: window.innerWidth / 2, y: window.innerHeight * 0.28 };
    const current = { ...target };
    let raf = 0;

    const tick = () => {
      current.x += (target.x - current.x) * LERP;
      current.y += (target.y - current.y) * LERP;

      const settled =
        Math.abs(target.x - current.x) < SETTLE_PX &&
        Math.abs(target.y - current.y) < SETTLE_PX;
      if (settled) {
        current.x = target.x;
        current.y = target.y;
      }

      const el = backdropRef.current;
      if (el) {
        el.style.setProperty("--mx", `${current.x.toFixed(1)}px`);
        el.style.setProperty("--my", `${current.y.toFixed(1)}px`);
      }

      raf = settled ? 0 : requestAnimationFrame(tick);
    };

    const onMove = (e: PointerEvent) => {
      target.x = e.clientX;
      target.y = e.clientY;
      if (!raf) {
        raf = requestAnimationFrame(tick);
      }
    };

    window.addEventListener("pointermove", onMove, { passive: true });
    return () => {
      window.removeEventListener("pointermove", onMove);
      if (raf) {
        cancelAnimationFrame(raf);
      }
    };
  }, []);

  return (
    <div ref={backdropRef} className="ambient-backdrop" aria-hidden="true">
      <div className="ambient-grid" />
      <div className="ambient-orb-a" />
      <div className="ambient-orb-b" />
      <div className="ambient-cursor-aura" />
    </div>
  );
};
