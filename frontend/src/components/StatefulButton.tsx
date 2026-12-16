import React from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Check, Loader2 } from "lucide-react";

/**
 * StatefulButton (Slice U2): button with loading / done feedback phases.
 * isLoading true -> false (without error) shows a transient "done" state
 * for 1200ms before reverting to idle. Colors come from CSS tokens only.
 */

type Phase = "idle" | "loading" | "done";

const DONE_DURATION_MS = 1200;

interface StatefulButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  isLoading: boolean;
  hasError?: boolean;
  doneLabel?: string;
  loadingLabel?: string;
  icon?: React.ReactNode;
  children: React.ReactNode;
}

export const StatefulButton: React.FC<StatefulButtonProps> = ({
  isLoading,
  hasError = false,
  doneLabel,
  loadingLabel,
  icon,
  children,
  ...rest
}) => {
  const [phase, setPhase] = React.useState<Phase>(isLoading ? "loading" : "idle");
  const prevLoading = React.useRef(isLoading);
  const doneTimer = React.useRef<number | null>(null);

  const clearDoneTimer = React.useCallback(() => {
    if (doneTimer.current !== null) {
      window.clearTimeout(doneTimer.current);
      doneTimer.current = null;
    }
  }, []);

  React.useEffect(() => {
    const wasLoading = prevLoading.current;
    prevLoading.current = isLoading;
    clearDoneTimer();

    if (isLoading) {
      setPhase("loading");
      return;
    }

    if (wasLoading && !hasError) {
      setPhase("done");
      doneTimer.current = window.setTimeout(() => {
        doneTimer.current = null;
        setPhase("idle");
      }, DONE_DURATION_MS);
    } else {
      setPhase("idle");
    }
  }, [isLoading, hasError, clearDoneTimer]);

  React.useEffect(() => clearDoneTimer, [clearDoneTimer]);

  const busy = phase === "loading";

  return (
    <button type="button" {...rest} disabled={busy || rest.disabled === true}>
      <AnimatePresence mode="wait" initial={false}>
        <motion.span
          key={phase}
          initial={{ opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -4 }}
          transition={{ duration: 0.13 }}
          style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
        >
          {phase === "loading" ? (
            <>
              <Loader2 size={14} className="spin" />
              <span>{loadingLabel ?? children}</span>
            </>
          ) : phase === "done" ? (
            <>
              <Check size={14} color="var(--positive)" />
              <span>{doneLabel ?? "Done"}</span>
            </>
          ) : (
            <>
              {icon}
              <span>{children}</span>
            </>
          )}
        </motion.span>
      </AnimatePresence>
    </button>
  );
};
