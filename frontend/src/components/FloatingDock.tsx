import React from "react";
import { motion, useMotionValue, useSpring, useTransform, type MotionValue } from "framer-motion";
import { Activity, Database, GitCompareArrows, Layers } from "lucide-react";
import type { MainTab } from "../api/types";

/**
 * Floating bottom dock (Slice U1): restrained macOS-style magnification driven
 * by pointer position, an animated active indicator pill, and crisp hover
 * labels. All colors come from CSS tokens — no hex literals.
 */

interface DockItemDef {
  id: MainTab;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
}

const DOCK_ITEMS: DockItemDef[] = [
  { id: "workbench", label: "Workbench", icon: Layers },
  { id: "compare", label: "Compare", icon: GitCompareArrows },
  { id: "stress", label: "Stress Test", icon: Activity },
  { id: "library", label: "Library & Data", icon: Database },
];

const MIN_SCALE = 1.0;
const MAX_SCALE = 1.18;
const MAGNET_RANGE = 110; // px from item center at which magnification peaks

interface DockItemProps {
  item: DockItemDef;
  mouseX: MotionValue<number>;
  isActive: boolean;
  onSelect: (tab: MainTab) => void;
}

const DockItem: React.FC<DockItemProps> = ({ item, mouseX, isActive, onSelect }) => {
  const ref = React.useRef<HTMLButtonElement | null>(null);
  const Icon = item.icon;

  const distance = useTransform(mouseX, (val: number) => {
    const bounds = ref.current?.getBoundingClientRect();
    if (!bounds) return Number.POSITIVE_INFINITY;
    return val - (bounds.x + bounds.width / 2);
  });

  const scaleRaw = useTransform(
    distance,
    [-MAGNET_RANGE, 0, MAGNET_RANGE],
    [MIN_SCALE, MAX_SCALE, MIN_SCALE]
  );
  const scale = useSpring(scaleRaw, { stiffness: 320, damping: 24, mass: 0.6 });

  return (
    <motion.button
      ref={ref}
      type="button"
      className={`floating-dock-item${isActive ? " is-active" : ""}`}
      style={{ scale }}
      onClick={() => onSelect(item.id)}
      aria-current={isActive ? "page" : undefined}
      aria-label={item.label}
    >
      {isActive && <motion.span layoutId="floating-dock-active" className="floating-dock-pill" />}
      <Icon size={20} />
      <span className="floating-dock-label">{item.label}</span>
    </motion.button>
  );
};

interface FloatingDockProps {
  activeTab: MainTab;
  onTabChange: (tab: MainTab) => void;
}

export const FloatingDock: React.FC<FloatingDockProps> = ({ activeTab, onTabChange }) => {
  const mouseX = useMotionValue(Number.POSITIVE_INFINITY);

  return (
    <nav
      className="floating-dock"
      aria-label="Primary"
      onMouseMove={(e) => mouseX.set(e.clientX)}
      onMouseLeave={() => mouseX.set(Number.POSITIVE_INFINITY)}
    >
      {DOCK_ITEMS.map((item) => (
        <DockItem
          key={item.id}
          item={item}
          mouseX={mouseX}
          isActive={item.id === activeTab}
          onSelect={onTabChange}
        />
      ))}
    </nav>
  );
};
