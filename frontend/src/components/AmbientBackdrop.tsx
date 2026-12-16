import React from "react";

/**
 * Fixed, decorative backdrop layer: interactive micro-dot grid canvas and two
 * slow-drifting ambient orbs. The dot grid nudges dots away from the pointer
 * within a compact radius, pauses its animation loop once every dot settles,
 * and draws a fully static grid under reduced motion or coarse pointers.
 * All colors are read live from CSS tokens — no hex literals here.
 */

const GAP = 24; // px between dot centers
const DOT_RADIUS = 1.15; // px
const PROXIMITY = 76; // px radius of pointer influence
const MAX_OFFSET = 5; // px maximum nudge away from the pointer
const EASE = 0.14; // per-frame easing toward the target offset
const SETTLE_EPS = 0.1; // px threshold below which a dot counts as settled

interface Dot {
  ox: number; // resting x
  oy: number; // resting y
  x: number; // current x offset
  y: number; // current y offset
}

export const AmbientBackdrop: React.FC = () => {
  const canvasRef = React.useRef<HTMLCanvasElement | null>(null);

  React.useEffect(() => {
    const canvas = canvasRef.current;
    const parent = canvas?.parentElement;
    if (!canvas || !parent) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const coarsePointer = window.matchMedia("(pointer: coarse)");
    const interactive = !reducedMotion.matches && !coarsePointer.matches;

    let dots: Dot[] = [];
    let logicalW = 0;
    let logicalH = 0;
    let dotColor = "";
    let accentColor = "";
    let pointerX = -10000;
    let pointerY = -10000;
    let pointerActive = false;
    let raf = 0;
    let running = false;

    const readTokens = () => {
      const styles = getComputedStyle(document.documentElement);
      dotColor = styles.getPropertyValue("--hairline-strong").trim();
      accentColor = styles.getPropertyValue("--accent").trim();
    };

    const buildGrid = () => {
      logicalW = parent.clientWidth;
      logicalH = parent.clientHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.round(logicalW * dpr));
      canvas.height = Math.max(1, Math.round(logicalH * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      dots = [];
      for (let y = GAP / 2; y < logicalH; y += GAP) {
        for (let x = GAP / 2; x < logicalW; x += GAP) {
          dots.push({ ox: x, oy: y, x: 0, y: 0 });
        }
      }
    };

    const draw = () => {
      ctx.clearRect(0, 0, logicalW, logicalH);
      const base = new Path2D();
      const moved = new Path2D();
      for (const d of dots) {
        const path =
          Math.abs(d.x) >= SETTLE_EPS || Math.abs(d.y) >= SETTLE_EPS ? moved : base;
        path.moveTo(d.ox + d.x + DOT_RADIUS, d.oy + d.y);
        path.arc(d.ox + d.x, d.oy + d.y, DOT_RADIUS, 0, Math.PI * 2);
      }
      ctx.fillStyle = dotColor;
      ctx.fill(base);
      ctx.fillStyle = accentColor;
      ctx.fill(moved);
    };

    const tick = () => {
      let settled = true;
      for (const d of dots) {
        let tx = 0;
        let ty = 0;
        if (pointerActive) {
          const dx = d.ox - pointerX;
          const dy = d.oy - pointerY;
          const dist = Math.hypot(dx, dy);
          if (dist > 0.0001 && dist < PROXIMITY) {
            const push = (1 - dist / PROXIMITY) * MAX_OFFSET;
            tx = (dx / dist) * push;
            ty = (dy / dist) * push;
          }
        }
        if (Math.abs(tx - d.x) <= SETTLE_EPS && Math.abs(ty - d.y) <= SETTLE_EPS) {
          d.x = tx;
          d.y = ty;
          if (Math.abs(d.x) < SETTLE_EPS && Math.abs(d.y) < SETTLE_EPS) {
            d.x = 0;
            d.y = 0;
          }
        } else {
          d.x += (tx - d.x) * EASE;
          d.y += (ty - d.y) * EASE;
          settled = false;
        }
      }
      draw();
      if (settled) {
        running = false;
        return;
      }
      raf = requestAnimationFrame(tick);
    };

    const wake = () => {
      if (running || !interactive) return;
      running = true;
      raf = requestAnimationFrame(tick);
    };

    const redrawStatic = () => {
      readTokens();
      buildGrid();
      draw();
    };

    const onPointerMove = (e: PointerEvent) => {
      const rect = canvas.getBoundingClientRect();
      pointerX = e.clientX - rect.left;
      pointerY = e.clientY - rect.top;
      pointerActive = true;
      wake();
    };

    const restDots = () => {
      pointerActive = false;
      wake();
    };

    const onResize = () => {
      redrawStatic();
      wake();
    };

    // Re-read tokens whenever the theme attribute flips.
    const themeObserver = new MutationObserver(() => {
      redrawStatic();
      wake();
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });

    redrawStatic();

    window.addEventListener("resize", onResize);
    if (interactive) {
      window.addEventListener("pointermove", onPointerMove, { passive: true });
      document.documentElement.addEventListener("mouseleave", restDots);
      window.addEventListener("blur", restDots);
    }

    return () => {
      cancelAnimationFrame(raf);
      themeObserver.disconnect();
      window.removeEventListener("resize", onResize);
      window.removeEventListener("pointermove", onPointerMove);
      document.documentElement.removeEventListener("mouseleave", restDots);
      window.removeEventListener("blur", restDots);
    };
  }, []);

  return (
    <div className="ambient-backdrop" aria-hidden="true">
      <canvas ref={canvasRef} className="ambient-dot-canvas" />
      <div className="ambient-orb-a" />
      <div className="ambient-orb-b" />
    </div>
  );
};
