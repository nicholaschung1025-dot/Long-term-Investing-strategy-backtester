import React, { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Loader2 } from "lucide-react";

interface MultiStepLoaderProps {
  active: boolean;
  title?: string;
  steps: string[];
  stepIntervalMs?: number;
  progress?: { completed: number; total: number } | null;
  onCancel?: () => void;
  cancelDisabled?: boolean;
}

export const MultiStepLoader: React.FC<MultiStepLoaderProps> = ({
  active,
  title,
  steps,
  stepIntervalMs,
  progress,
  onCancel,
  cancelDisabled = false,
}) => {
  const [currentIdx, setCurrentIdx] = useState(0);

  const progressActive = Boolean(progress && progress.total > 0);
  const ratio = progressActive
    ? Math.min(1, Math.max(0, (progress!.completed ?? 0) / progress!.total))
    : 0;
  const pct = Math.round(ratio * 100);
  // Drive steps from progress ratio while it is active; timed fallback otherwise.
  const activeIdx = progressActive
    ? Math.min(steps.length - 1, Math.floor(ratio * steps.length))
    : currentIdx;

  useEffect(() => {
    if (!active) {
      setCurrentIdx(0);
      return;
    }
    if (progressActive) {
      return;
    }
    const timer = window.setInterval(() => {
      setCurrentIdx((idx) => Math.min(idx + 1, Math.max(0, steps.length - 1)));
    }, stepIntervalMs ?? 850);
    return () => window.clearInterval(timer);
  }, [active, progressActive, steps.length, stepIntervalMs]);

  return (
    <AnimatePresence initial={false}>
      {active && (
        <motion.div
          className="hairline-panel"
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: "auto", opacity: 1 }}
          exit={{ height: 0, opacity: 0 }}
          transition={{ duration: 0.18, ease: "easeOut" }}
          style={{ overflow: "hidden" }}
        >
          <div style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                minHeight: 22,
              }}
            >
              {title && <div className="section-kicker">{title}</div>}
              {onCancel && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={onCancel}
                  disabled={cancelDisabled}
                  style={{ marginLeft: "auto" }}
                >
                  Cancel
                </button>
              )}
            </div>
            {progressActive && (
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div
                  style={{
                    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
                    fontSize: 12,
                    color: "var(--text-primary)",
                  }}
                >
                  {`${progress!.completed} / ${progress!.total} (${pct}%)`}
                </div>
                <div style={{ height: 3, background: "var(--hairline)", borderRadius: 2, overflow: "hidden" }}>
                  <div
                    style={{
                      height: 3,
                      width: `${pct}%`,
                      background: "var(--accent)",
                      transition: "width 180ms ease-out",
                    }}
                  />
                </div>
              </div>
            )}
            {steps.map((step, idx) => (
              <div key={idx} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                {idx < activeIdx ? (
                  <Check size={14} color="var(--positive)" />
                ) : idx === activeIdx ? (
                  <motion.span
                    animate={{ rotate: 360 }}
                    transition={{ repeat: Infinity, duration: 0.9, ease: "linear" }}
                    style={{ display: "inline-flex" }}
                  >
                    <Loader2 size={14} color="var(--accent)" />
                  </motion.span>
                ) : (
                  <span
                    style={{
                      width: 14,
                      height: 14,
                      display: "inline-flex",
                      alignItems: "center",
                      justifyContent: "center",
                    }}
                  >
                    <span
                      style={{
                        width: 5,
                        height: 5,
                        borderRadius: "50%",
                        backgroundColor: "var(--text-muted)",
                        opacity: 0.55,
                      }}
                    />
                  </span>
                )}
                <span style={{ color: idx === activeIdx ? "var(--text-primary)" : "var(--text-muted)" }}>{step}</span>
              </div>
            ))}
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
};
