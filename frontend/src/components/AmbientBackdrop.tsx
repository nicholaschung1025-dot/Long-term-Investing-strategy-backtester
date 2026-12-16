import React from "react";

/**
 * Fixed, decorative backdrop layer: static micro-dot grid and two slow-drifting
 * ambient orbs with zero pointer listeners or continuous JS loops.
 */
export const AmbientBackdrop: React.FC = () => (
  <div className="ambient-backdrop" aria-hidden="true">
    <div className="ambient-grid" />
    <div className="ambient-orb-a" />
    <div className="ambient-orb-b" />
  </div>
);
