import React, { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Loader2 } from "lucide-react";

interface MultiStepLoaderProps {
  active: boolean;
  title?: string;
  steps: string[];
  stepIntervalMs?: number;
}

export const MultiStepLoader: React.FC<MultiStepLoaderProps> = ({ active, title, steps, stepIntervalMs }) => {
  const [currentIdx, setCurrentIdx] = useState(0);

  useEffect(() => {
    if (!active) {
      setCurrentIdx(0);
      return;
    }
    const timer = window.setInterval(() => {
      setCurrentIdx((idx) => Math.min(idx + 1, Math.max(0, steps.length - 1)));
    }, stepIntervalMs ?? 850);
    return () => window.clearInterval(timer);
  }, [active, steps.length, stepIntervalMs]);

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
            {title && <div className="section-kicker">{title}</div>}
            {steps.map((step, idx) => (
              <div key={idx} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                {idx < currentIdx ? (
                  <Check size={14} color="var(--positive)" />
                ) : idx === currentIdx ? (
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
                <span style={{ color: idx === currentIdx ? "var(--text-main)" : "var(--text-muted)" }}>{step}</span>
              </div>
            ))}
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
};
